import logging
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login, update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import INTERNAL_RESET_SESSION_TOKEN
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.utils.translation import gettext_noop as N_
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic import FormView, TemplateView

from apps.audit.models import AuditEvent
from apps.audit.services import (
    DENIED,
    SUCCESS,
    hash_identifier,
    record_business_event,
    record_security_event,
)
from apps.core import features

from . import reauth, services
from .access import VerifiedAccountRequiredMixin, account_ready
from .forms import (
    AccountPasswordChangeForm,
    AccountPasswordResetForm,
    AccountSetPasswordForm,
    EmailChangeConfirmForm,
    EmailChangeForm,
    EmailRequestForm,
    LoginForm,
    ProfileForm,
    RegistrationForm,
)
from .models import PendingEmailChange
from .throttling import (
    EMAIL_CHANGE_REQUESTS_PER_ACCOUNT,
    EMAIL_CHANGE_REQUESTS_PER_ADDRESS,
    EMAIL_REQUESTS_PER_ACCOUNT,
    EMAIL_REQUESTS_PER_IP,
    REGISTRATIONS_PER_IDENTIFIER,
    REGISTRATIONS_PER_IP,
    REGISTRATIONS_PER_PHONE,
    client_ip_for_limits,
)
from .tokens import email_change_token_generator, password_reset_token_generator, verification_token_generator

security_log = logging.getLogger("clipcash.security")

User = get_user_model()

TOO_MANY_REQUESTS = _("Too many requests. Please wait a while and try again.")
INVALID_LINK_TEMPLATE = "accounts/link_invalid.html"
# PRD-03A: instant sign-up cannot hide that an identifier is taken; attempts are rate-limited.
DUPLICATE_REGISTRATION = {
    "email": _("An account already uses this email address. Sign in instead, or reset your password."),
    "username": _("This username is already taken. Please choose another one."),
}
DUPLICATE_PHONE_REGISTRATION = _("An account already uses this mobile number. Sign in instead, or contact "
                                 "support if it is yours and you cannot sign in.")


def no_referrer(view):
    """RG-03: a page served at a token-bearing URL must not send that URL as the Referer of
    its own stylesheet, script or image requests (web-server logs record Referer).

    REG-01: "strict-origin", not "no-referrer". Browsers send at most the origin
    (https://host/), never the path holding the token. Under "no-referrer" they also send
    ``Origin: null`` with the page's own form POST, which Django's CSRF check rightly
    refuses, so activation, email confirmation and password reset failed in real browsers."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        response["Referrer-Policy"] = "strict-origin"
        return response

    return wrapped


def _email_request_allowed(request, email):
    """Throttle outgoing account emails per IP (when the client IP is known) and per address."""
    ip = client_ip_for_limits(request)
    email = User.objects.normalize_email(email)
    if (ip and EMAIL_REQUESTS_PER_IP.is_limited(ip)) or EMAIL_REQUESTS_PER_ACCOUNT.is_limited(email):
        security_log.warning("email_request_throttled ip=%s", ip or "-")
        return False
    if ip:
        EMAIL_REQUESTS_PER_IP.hit(ip)
    EMAIL_REQUESTS_PER_ACCOUNT.hit(email)
    return True


def _email_change_allowed(request, new_email):
    """Limits per account, per requested address and per IP (when the client IP is known)."""
    ip = client_ip_for_limits(request)
    account = request.user.pk
    if (
        EMAIL_CHANGE_REQUESTS_PER_ACCOUNT.is_limited(account)
        or EMAIL_CHANGE_REQUESTS_PER_ADDRESS.is_limited(new_email)
        or (ip and EMAIL_REQUESTS_PER_IP.is_limited(ip))
    ):
        return False
    EMAIL_CHANGE_REQUESTS_PER_ACCOUNT.hit(account)
    EMAIL_CHANGE_REQUESTS_PER_ADDRESS.hit(new_email)
    if ip:
        EMAIL_REQUESTS_PER_IP.hit(ip)
    return True


# What the owner sees of their own account's audit trail: labels and times only,
# never addresses, IP details or metadata.
SECURITY_ACTIVITY = {
    "auth.login.succeeded": ("sign-in", _("Signed in")),
    "auth.login.failed": ("sign-in", _("Failed sign-in attempt")),
    "auth.password.changed": ("password", _("Password changed")),
    "auth.password_reset.completed": ("password", _("Password reset by email")),
    "auth.current_password.failed": ("password", _("Incorrect current password entered")),
    "account.email_change.requested": ("email", _("Email address change requested")),
    "account.email_change.cancelled": ("email", _("Email address change cancelled")),
    "account.email_changed": ("email", _("Email address changed")),
    "account.email_confirmed": ("email", _("Email address confirmed")),
    "account.profile_updated": ("profile", _("Profile updated")),
}


def _security_activity(user, limit=8):
    events = (AuditEvent.objects
              .filter(target_app_label="accounts", target_model="user", target_id=str(user.pk),
                      action__in=SECURITY_ACTIVITY)
              .order_by("-occurred_at").values("action", "occurred_at")[:limit])
    return [{"kind": SECURITY_ACTIVITY[event["action"]][0], "text": SECURITY_ACTIVITY[event["action"]][1],
             "when": event["occurred_at"]} for event in events]


class AnonymousOnlyMixin:
    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("accounts:profile")
        return super().dispatch(request, *args, **kwargs)


# --- Registration and verification ---------------------------------------------


class RegisterView(AnonymousOnlyMixin, FormView):
    template_name = "accounts/register.html"
    form_class = RegistrationForm
    success_url = reverse_lazy("dashboard")

    def dispatch(self, request, *args, **kwargs):
        # Checked on GET and POST; existing PENDING accounts can still activate.
        if not request.user.is_authenticated and not features.is_enabled("registration"):
            return render(request, "accounts/registration_closed.html", status=403)
        if request.method == "GET" and request.GET.get("ref"):
            from apps.referrals.services import remember_code

            remember_code(request, request.GET["ref"])  # REF-01: a shared ?ref= link.
        return super().dispatch(request, *args, **kwargs)

    def get_form(self, form_class=None):
        from apps.referrals.services import tracking_open

        form = super().get_form(form_class)
        if not tracking_open():  # REF-01: programme paused: no referral box, nothing recorded.
            form.fields.pop("referral_code", None)
        return form

    def get_initial(self):
        from apps.referrals.services import remembered_code

        return {**super().get_initial(), "referral_code": remembered_code(self.request)}

    def form_valid(self, form):
        ip = client_ip_for_limits(self.request)  # None: unknown client; the per-identifier limit still applies.
        method, contact = form.contact
        # Numbers keep their own limit (REG-02); email addresses use the identifier limit (REG-03).
        limit = REGISTRATIONS_PER_PHONE if method == "phone" else REGISTRATIONS_PER_IDENTIFIER
        if (ip and REGISTRATIONS_PER_IP.is_limited(ip)) or limit.is_limited(contact):
            security_log.warning("registration_throttled ip=%s", ip or "-")
            form.add_error(None, TOO_MANY_REQUESTS)
            return self.form_invalid(form)
        if ip:
            REGISTRATIONS_PER_IP.hit(ip)
        limit.hit(contact)
        from apps.referrals.services import SESSION_KEY, remembered_code

        code = form.cleaned_data.get("referral_code", "")
        source = "LINK" if code and code == remembered_code(self.request) else "CODE"
        try:
            user = services.register_member(
                contact_method=method, contact=contact, password=form.cleaned_data["password1"],
                first_name=form.cleaned_data["first_name"], last_name=form.cleaned_data["last_name"],
                request=self.request, referral_code=code, referral_source=source)
        except services.DuplicatePhoneNumber:
            form.add_error("phone_number", ValidationError(DUPLICATE_PHONE_REGISTRATION, code="duplicate"))
            return self.form_invalid(form)
        except services.DuplicateIdentifier as duplicate:
            form.add_error(services.REGISTRATION_FIELDS[duplicate.method],
                           ValidationError(DUPLICATE_REGISTRATION[duplicate.method], code="duplicate"))
            return self.form_invalid(form)
        # PRD-03A: every sign-up is signed in at once; nothing is emailed and nothing must be confirmed.
        self.request.session.pop(SESSION_KEY, None)
        from apps.core.language import remember_new_account_language

        remember_new_account_language(self.request, user)  # ACC-01: the language chosen on this page.
        self.request._login_interface = "registration"
        login(self.request, user, backend="apps.accounts.backends.AccountStatusBackend")
        messages.success(self.request, _("Welcome to ClipCash. Activate your account to watch videos."))
        if features.is_enabled("memberships"):
            from apps.memberships.services import MembershipError, ensure_activation_pending
            try:
                pending = ensure_activation_pending(user)
                return redirect("payments:manual_pay", subscription_id=pending.pk)
            except MembershipError:
                return redirect("memberships:mine")
        return redirect("dashboard")


class RegisterDoneView(TemplateView):
    """PRD-01 legacy page ("Check your email"); PRD-03A sign-up no longer redirects here."""

    template_name = "accounts/register_done.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(valid_hours=max(1, settings.ACCOUNTS_EMAIL_VERIFICATION_TIMEOUT // 3600),
                                        **kwargs)


@method_decorator([never_cache, no_referrer], name="dispatch")
class ActivateAccountView(auth_views.PasswordResetConfirmView):
    """
    The emailed activation link. Like Django's reset flow, the token is moved into
    the session and the URL replaced, so it never appears in later requests.
    The account becomes ACTIVE only when the owner sets a password here.
    """

    template_name = "accounts/activate_account.html"
    form_class = AccountSetPasswordForm
    token_generator = verification_token_generator
    success_url = reverse_lazy("accounts:activation_complete")
    post_reset_login = False

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        # PRD-01: email sign-ups already chose a password; they activate through confirm_email.
        return (user if user is not None and user.status == User.Status.PENDING
                and not user.email_ownership_required else None)

    def form_valid(self, form):
        token = self.request.session.pop(INTERNAL_RESET_SESSION_TOKEN, None)
        user = services.activate_account(self.user.pk, token, form.cleaned_data["new_password1"])
        if user is None:
            return render(self.request, INVALID_LINK_TEMPLATE, status=400)
        return HttpResponseRedirect(self.get_success_url())


class ActivationCompleteView(TemplateView):
    template_name = "accounts/activation_complete.html"


@method_decorator([never_cache, no_referrer], name="dispatch")
class ConfirmEmailView(View):
    """Email confirmation for ACTIVE accounts. GET only shows a button, so link
    scanners cannot confirm; POST confirms once."""

    template_name = "accounts/confirm_email.html"

    def _user(self, uidb64, token):
        user = auth_views.PasswordResetConfirmView().get_user(uidb64)
        if (
            user is None
            or not (user.status == User.Status.ACTIVE or services.is_awaiting_email_confirmation(user))
            or user.email_verified
            or not verification_token_generator.check_token(user, token)
        ):
            return None
        return user

    @staticmethod
    def _needs_owner(request, user):
        """REG-04/PRD-01: when an account created by public sign-up has ANOTHER way to sign in
        (a mobile number or a username), its address is confirmed only by the signed-in owner,
        so whoever reads a mistyped address cannot attach it to the account. An email sign-up
        (PENDING, the address is its only identifier) is confirmed by the link itself: opening
        it proves the inbox, which is exactly what is being verified."""
        if not user.email_ownership_required or services.is_awaiting_email_confirmation(user):
            return False
        return not request.user.is_authenticated or request.user.pk != user.pk

    def _sign_in_first(self, request):
        return render(request, "accounts/confirm_email_sign_in.html", {"next": request.path}, status=403)

    def get(self, request, uidb64, token):
        user = self._user(uidb64, token)
        if user is None:
            return render(request, INVALID_LINK_TEMPLATE, status=400)
        if self._needs_owner(request, user):
            return self._sign_in_first(request)
        return render(request, self.template_name)

    def post(self, request, uidb64, token):
        user = self._user(uidb64, token)
        if user is None:
            return render(request, INVALID_LINK_TEMPLATE, status=400)
        if self._needs_owner(request, user):
            return self._sign_in_first(request)
        activating = services.is_awaiting_email_confirmation(user)
        if services.confirm_email(user.pk, token) is None:
            return render(request, INVALID_LINK_TEMPLATE, status=400)
        if request.user.is_authenticated and request.user.pk == user.pk:
            messages.success(request, _("Your email address is confirmed."))
            return redirect("dashboard")
        # PRD-01: never signed in by a link; the member signs in with the address and password.
        return render(request, "accounts/confirm_email_complete.html", {"activated": activating})


class ResendVerificationView(FormView):
    template_name = "accounts/resend_verification.html"
    form_class = EmailRequestForm
    success_url = reverse_lazy("accounts:resend_verification_done")

    def post(self, request, *args, **kwargs):
        # Signed-in unverified users resend to their own address; no form needed.
        if request.user.is_authenticated:
            if not request.user.email_verified and _email_request_allowed(
                request, request.user.email
            ):
                services.send_verification_email(request.user, request)
            messages.info(request, _("If your email address still needs confirming, a link is on its way."))
            # Optional confirmation (PRD-03A): members go back to their account page.
            return redirect("accounts:profile" if account_ready(request.user) else "accounts:verification_required")
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        email = form.cleaned_data["email"]
        if _email_request_allowed(self.request, email):
            services.request_verification_email(email, self.request)
        return super().form_valid(form)


class ResendVerificationDoneView(TemplateView):
    template_name = "accounts/resend_verification_done.html"


@method_decorator(never_cache, name="dispatch")
class VerificationRequiredView(LoginRequiredMixin, TemplateView):
    """PRD-03A/03B: only staff without a confirmed address (or mobile number) are held here.
    Everyone who may use the site (every member) is sent straight to the dashboard, so an old
    bookmark, a stale ?next= or a cached link to this URL can never trap them. Never cached."""

    template_name = "accounts/verification_required.html"

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and account_ready(request.user):
            return redirect("dashboard")
        return super().dispatch(request, *args, **kwargs)



# --- Sign in and out ------------------------------------------------------------


class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    authentication_form = LoginForm
    redirect_authenticated_user = True

    def get_success_url(self):
        # Respect Django's validated local `next` target, then guide members without
        # an active entitlement into the activation journey.
        target = self.get_redirect_url()
        if target:
            return target
        if self.request.user.is_staff:
            return reverse_lazy("administration:overview")
        if self.request.user.advertiser_memberships.filter(is_active=True).exists():
            return reverse_lazy("advertising:home")
        if features.is_enabled("memberships") and not self.request.user.is_staff:
            from apps.memberships.access import check_access

            if not check_access(self.request.user):
                return reverse_lazy("memberships:mine")
        return reverse_lazy("dashboard")


class LogoutView(auth_views.LogoutView):
    """GET shows a confirmation page; only POST (with CSRF token) signs out."""

    http_method_names = ["get", "post", "options"]
    template_name = "accounts/logout_confirm.html"

    def get(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect("accounts:login")
        return render(request, self.template_name)

    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)


class AccountUnavailableView(TemplateView):
    template_name = "accounts/account_unavailable.html"


# --- Passwords ------------------------------------------------------------------


class PasswordResetView(auth_views.PasswordResetView):
    template_name = "accounts/password_reset_form.html"
    form_class = AccountPasswordResetForm
    email_template_name = "accounts/email/password_reset_body.txt"
    subject_template_name = "accounts/email/password_reset_subject.txt"
    token_generator = password_reset_token_generator
    success_url = reverse_lazy("accounts:password_reset_done")

    def form_valid(self, form):
        email = form.cleaned_data["email"]
        allowed = _email_request_allowed(self.request, email)
        record_security_event(
            "auth.password_reset.requested",
            outcome=SUCCESS if allowed else DENIED,
            metadata={"identifier_hash": hash_identifier(email), "throttled": not allowed},
        )
        if not allowed:
            return redirect(self.success_url)  # Same response; nothing is sent.
        return super().form_valid(form)


class PasswordResetDoneView(auth_views.PasswordResetDoneView):
    template_name = "accounts/password_reset_done.html"


@method_decorator([never_cache, no_referrer], name="dispatch")
class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    template_name = "accounts/password_reset_confirm.html"
    form_class = AccountSetPasswordForm
    token_generator = password_reset_token_generator
    success_url = reverse_lazy("accounts:password_reset_complete")
    post_reset_login = False

    def get_user(self, uidb64):
        user = super().get_user(uidb64)
        # PRD-03A: the address must still be one that may recover the account when the link is used.
        return (user if user is not None and user.status == User.Status.ACTIVE and user.email_recovers_account
                else None)

    def form_valid(self, form):
        with transaction.atomic():
            response = super().form_valid(form)  # Saves the new password.
            services.discard_email_change(form.user)
            # PRD-03A: the link reached this inbox, so the address is now proven (no-op if it was).
            services.confirm_email_by_reset(form.user)
            services.email_password_changed(form.user, self.request)
            record_business_event("auth.password_reset.completed", actor=form.user, target=form.user)
            services.notify_account(form.user, "password_reset", N_("Your password was reset"),
                                    N_("If you did not do this, reset your password again now and contact ClipCash."),
                                    key=f"password_reset:{form.user.pk}:{timezone.now().isoformat()}")
        return response


class PasswordResetCompleteView(auth_views.PasswordResetCompleteView):
    template_name = "accounts/password_reset_complete.html"


class PasswordChangeView(auth_views.PasswordChangeView):
    """Keeps the current session and ends all others (update_session_auth_hash)."""

    template_name = "accounts/password_change_form.html"
    form_class = AccountPasswordChangeForm
    success_url = reverse_lazy("accounts:password_change_done")

    def form_valid(self, form):
        with transaction.atomic():
            response = super().form_valid(form)  # Saves the password, keeps this session.
            services.discard_email_change(self.request.user)
            services.email_password_changed(self.request.user, self.request)
            record_business_event("auth.password.changed", target=self.request.user)
            services.notify_account(self.request.user, "password_changed", N_("Your password was changed"),
                                    N_("Other sessions were signed out. If this was not you, reset your password now."),
                                    key=f"password_changed:{self.request.user.pk}:{timezone.now().isoformat()}")
        return response


class PasswordChangeDoneView(auth_views.PasswordChangeDoneView):
    template_name = "accounts/password_change_done.html"


# --- Profile ------------------------------------------------------------------


class ProfileView(VerifiedAccountRequiredMixin, TemplateView):
    template_name = "accounts/profile.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        membership = None
        from apps.core import features

        if features.is_enabled("memberships"):
            from apps.memberships.access import check_access

            membership = check_access(self.request.user).subscription
        context.update({
            "nav": "profile", "membership": membership, "breadcrumbs": [("Dashboard", "dashboard")],
            "pending_email_change": services.pending_email_change(self.request.user),
            "email_change_available": services.email_change_available(self.request.user),
            "activity": _security_activity(self.request.user),
        })
        return context


class AccountPageMixin(VerifiedAccountRequiredMixin):
    """A page inside "Profile and security". Every one acts on request.user alone."""

    success_url = reverse_lazy("accounts:profile")

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            nav="profile", breadcrumbs=[("Dashboard", "dashboard"), ("Profile and security", "accounts:profile")],
            **kwargs,
        )


class ProfileEditView(AccountPageMixin, FormView):
    template_name = "accounts/profile_edit.html"
    form_class = ProfileForm

    def get_form_kwargs(self):
        # A separate copy: validating bad input must not alter request.user, which the page shows.
        return {**super().get_form_kwargs(), "instance": User.objects.get(pk=self.request.user.pk)}

    def form_valid(self, form):
        try:
            changed = services.update_profile(
                self.request.user, **{name: getattr(form.instance, name) for name in services.PROFILE_FIELDS}
            )
        except IntegrityError:  # Another account took the phone number after validation.
            form.add_error("phone_number", ProfileForm.Meta.error_messages["phone_number"]["unique"])
            return self.form_invalid(form)
        if "phone_number" in changed:  # A new sign-in number: keep this session, end the others.
            update_session_auth_hash(self.request, User.objects.get(pk=self.request.user.pk))
        messages.success(self.request, _("Your profile was updated.") if changed else _("Nothing to change."))
        return super().form_valid(form)


class EmailChangeAvailableMixin:
    def dispatch(self, request, *args, **kwargs):
        if not services.email_change_available(request.user):
            messages.warning(request, _("Email address changes are not available for this account at the moment."))
            return redirect("accounts:profile")
        return super().dispatch(request, *args, **kwargs)


@method_decorator(sensitive_post_parameters("current_password"), name="dispatch")
class EmailChangeRequestView(AccountPageMixin, EmailChangeAvailableMixin, FormView):
    template_name = "accounts/email_change_form.html"
    form_class = EmailChangeForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def form_valid(self, form):
        new_email = form.cleaned_data["new_email"]
        if not _email_change_allowed(self.request, new_email):
            record_security_event("account.email_change.denied", outcome=DENIED, target=self.request.user,
                                  metadata={"reason": "throttled"})
            form.add_error(None, TOO_MANY_REQUESTS)
            return self.form_invalid(form)
        services.request_email_change(self.request.user, new_email, self.request)
        reauth.mark(self.request, self.request.user)  # The form has just checked the current password.
        # Worded so it does not say whether the address is already registered.
        messages.success(self.request, _("If that address can be used, a confirmation link is on its way to it. "
                                         "Your email address stays the same until the link is used."))
        return super().form_valid(form)


class EmailChangeCancelView(VerifiedAccountRequiredMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request):
        if services.cancel_email_change(request.user):
            messages.success(request, _("The email address change was cancelled."))
        return redirect("accounts:profile")


# RG-03: the emailed link's token is kept in the session, never in a later URL.
EMAIL_CHANGE_SESSION_KEY = "_clipcash_email_change_link"


@method_decorator([never_cache, no_referrer], name="dispatch")
class EmailChangeLinkView(View):
    """
    The emailed link (RG-03). Changes nothing: it checks the token, moves it into the
    session and redirects to a page whose URL holds no token, like Django's password
    reset. The token therefore reaches server and proxy logs once, never appears in a
    Referer header or a later URL, and the change itself needs the signed-in owner.
    """

    http_method_names = ["get", "head", "options"]

    def get(self, request, pk, token):
        change = PendingEmailChange.objects.select_related("user").filter(pk=pk).first()
        if change is None or not email_change_token_generator.check_token(change, token):
            return render(request, INVALID_LINK_TEMPLATE, status=400)
        request.session[EMAIL_CHANGE_SESSION_KEY] = {"pk": str(pk), "token": token}
        return redirect("accounts:email_change_review", pk=pk)


@method_decorator([never_cache, no_referrer, sensitive_post_parameters("current_password")], name="dispatch")
class EmailChangeReviewView(LoginRequiredMixin, EmailChangeAvailableMixin, FormView):
    """
    Completes a change (RG-03). Requires: the link opened in this browser (token in the
    session), a signed-in session of the account that asked for the change, and a recent
    password confirmation (apps.accounts.reauth). Anyone else, including another
    signed-in account, gets the invalid-link page and the owner's link stays usable.
    On success every other session of the account ends (the session hash covers the
    address) and this one continues.
    """

    template_name = "accounts/email_change_confirm.html"
    form_class = EmailChangeConfirmForm

    def _pending(self, pk):
        stash = self.request.session.get(EMAIL_CHANGE_SESSION_KEY)
        if not isinstance(stash, dict) or stash.get("pk") != str(pk):
            return None, None
        change = PendingEmailChange.objects.select_related("user").filter(pk=pk).first()
        if change is None or not email_change_token_generator.check_token(change, stash.get("token", "")):
            self.request.session.pop(EMAIL_CHANGE_SESSION_KEY, None)
            return None, None
        return change, stash["token"]

    def _checked(self, pk):
        change, token = self._pending(pk)
        if change is None:
            return render(self.request, INVALID_LINK_TEMPLATE, status=400)
        if change.user_id != self.request.user.pk:
            self.request.session.pop(EMAIL_CHANGE_SESSION_KEY, None)
            record_security_event("account.email_change.denied", outcome=DENIED, target=self.request.user,
                                  metadata={"reason": "other_account"})
            return render(self.request, INVALID_LINK_TEMPLATE, status=400)
        self.change, self.token = change, token
        return None

    def get(self, request, pk):
        return self._checked(pk) or super().get(request)

    def post(self, request, pk):
        return self._checked(pk) or super().post(request)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user,
                "require_password": not reauth.is_fresh(self.request, self.request.user)}

    def get_context_data(self, **kwargs):
        return super().get_context_data(new_email=self.change.new_email, **kwargs)

    def form_valid(self, form):
        if form.require_password:
            reauth.mark(self.request, self.request.user)
        account = services.confirm_email_change(self.change.pk, self.token, self.request.user)
        self.request.session.pop(EMAIL_CHANGE_SESSION_KEY, None)
        if account is None:
            return render(self.request, INVALID_LINK_TEMPLATE, status=400)
        update_session_auth_hash(self.request, account)  # Keep this session; every other one ends.
        return render(self.request, "accounts/email_change_complete.html")


# --- PAY-LIVE-01F-B: SMS phone verification -------------------------------------------------


@method_decorator([never_cache, sensitive_post_parameters("code")], name="dispatch")
class PhoneVerificationView(VerifiedAccountRequiredMixin, View):
    """Send a code to the account's own mobile number, then enter it. Every rule (expiry,
    single use, attempts, cooldown, limits, the exact current number) is enforced by
    apps.accounts.phone_verification. Codes never appear in pages, messages or logs."""

    template_name = "accounts/phone_verify.html"

    def _render(self, request, form=None, status=200):
        from .forms import PhoneCodeForm
        from .phone_verification import active_challenge, sms_delivery_available

        user = request.user
        challenge = active_challenge(user) if user.phone_number and not user.phone_verified else None
        return render(request, self.template_name, {
            "nav": "profile", "available": sms_delivery_available(), "challenge": challenge,
            "form": form or PhoneCodeForm(),
            "minutes": max(1, settings.PHONE_VERIFICATION_CODE_TTL_SECONDS // 60),
            "breadcrumbs": [("Dashboard", "dashboard"), ("Profile and security", "accounts:profile")],
        }, status=status)

    def get(self, request):
        return self._render(request)

    def post(self, request):
        from . import phone_verification as pv
        from .forms import PhoneCodeForm

        action = request.POST.get("action")
        if action == "send":
            try:
                pv.request_phone_verification(request.user, request)
            except pv.RateLimited as error:
                if error.retry_after:
                    messages.error(request, _("Please wait %(s)s seconds before asking for another code.")
                                   % {"s": error.retry_after})
                else:
                    messages.error(request, _("Too many codes were requested. Please try again later."))
                return self._render(request, status=429)
            except pv.NothingToVerify as error:
                messages.info(request, _("This mobile number is already verified.") if error.code == "already_verified"
                              else _("Add a mobile number to your account first."))
                return redirect("accounts:profile")
            except pv.PhoneVerificationUnavailable:
                messages.error(request, _("We could not send a code by SMS. Please try again later."))
                return self._render(request, status=503)
            messages.success(request, _("If your mobile number can receive text messages, a code is on its way. "
                                        "It expires in %(m)s minutes.")
                             % {"m": max(1, settings.PHONE_VERIFICATION_CODE_TTL_SECONDS // 60)})
            return redirect("accounts:phone_verify")
        if action == "confirm":
            form = PhoneCodeForm(request.POST)
            if not form.is_valid():
                return self._render(request, form, status=400)
            try:
                pv.confirm_phone_verification(request.user, form.cleaned_data["code"], request)
            except pv.RateLimited:
                messages.error(request, _("Too many attempts. Please try again later."))
                return self._render(request, status=429)
            except pv.AttemptsExhausted:
                messages.error(request, _("Too many incorrect codes. Ask for a new code."))
                return self._render(request, status=400)
            except pv.InvalidCode:
                form.add_error("code", _("That code is not valid or has expired. Check it, or ask for a new code."))
                return self._render(request, form, status=400)
            messages.success(request, _("Your mobile number is verified."))
            return redirect("accounts:profile")
        return self._render(request, status=400)
