"""
Membership services: the only supported way to change plans and subscriptions.

Policies (see docs/architecture/memberships.md):

* One membership period at a time; renewals and plan changes start when the
  current period ends (no proration). At most one queued period, and only
  within MEMBERSHIPS_RENEWAL_WINDOW_DAYS of the current expiry.
* Members choose a plan, creating a PENDING subscription that snapshots the
  plan's current terms. It stays pending (honouring the quoted price) until a
  verified payment activates it or MEMBERSHIPS_PENDING_DAYS pass.
* Paid activation happens ONLY in activate_with_verified_payment(), which
  requires the live_payments feature (locked off), a registered payment
  verifier that independently confirms the payment, an exact amount match and
  a unique reference. The one other paid path (PAY-01) is
  activate_with_manual_payment(), used only by apps.payments.manual.approve()
  after an authorized staff member verified a manual provider payment in the
  official provider records; it needs the manual_membership_payments feature.
  Nothing else can mark a subscription paid, and members never can.
* Complimentary grants are a separate, explicitly labelled policy: Super
  Administrator only, a reason, a fixed expiry, amount paid 0, and only when
  MEMBERSHIPS_COMPLIMENTARY_GRANTS_ENABLED is set in a restricted demonstration.
* Cancellation is immediate and ends access. Members may cancel only their own
  pending choices; administrators cancel active memberships. No automatic
  renewal and no automatic refunds.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop as N_

from apps.audit.services import DENIED, FAILURE, record_business_event, record_security_event
from apps.core import features
from apps.core.locking import transaction_lock_mariadb

from .models import MAX_DURATION_DAYS, MembershipPlan, MembershipPlanVersion, Subscription

S = Subscription.Status
R = Subscription.Reason
PLAN_TERMS = ("name", "price_amount", "duration_days", "benefits", "entitlements")
PLAN_EDITABLE = PLAN_TERMS + ("description", "display_order", "is_public")

ACTIVATION_PLAN_CODE = "clipcash_activation"
ACTIVATION_ENTITLEMENTS = ["videos.standard", "videos.hd", "videos.premium"]


@transaction.atomic
def ensure_activation_plan(*, fee=None):
    """Create or reuse the one internal activation plan. Package plans remain historical
    records but are no longer public or selectable."""
    if connection.vendor == "mysql":
        transaction_lock_mariadb("membership.activation.plan")
    else:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                           ["membership.activation.plan"])
    plan = MembershipPlan.objects.select_for_update().filter(code=ACTIVATION_PLAN_CODE).first()
    fee = int(fee) if fee is not None else (plan.price_amount if plan else 1000)
    with transaction.atomic():
        if plan is None:
            plan = MembershipPlan.objects.create(
                code=ACTIVATION_PLAN_CODE, name="ClipCash Account Activation",
                description="One account activation fee for access to eligible ClipCash member videos.",
                price_amount=fee, currency="TZS", duration_days=3660,
                benefits=[], entitlements=ACTIVATION_ENTITLEMENTS, display_order=1,
                status=MembershipPlan.Status.ACTIVE, is_public=False,
            )
            MembershipPlanVersion.objects.create(
                plan=plan, version=plan.version, name=plan.name, price_amount=plan.price_amount,
                currency=plan.currency, duration_days=plan.duration_days, benefits=[],
                entitlements=ACTIVATION_ENTITLEMENTS,
            )
        elif plan.price_amount != fee:
            plan.price_amount = fee
            plan.name = "ClipCash Account Activation"
            plan.description = "One account activation fee for access to eligible ClipCash member videos."
            plan.is_public = False
            plan.entitlements = ACTIVATION_ENTITLEMENTS
            plan.duration_days = 3660
            plan.version += 1
            plan.save(update_fields=["price_amount", "name", "description", "is_public", "entitlements",
                                     "duration_days", "version", "updated_at"])
            MembershipPlanVersion.objects.create(
                plan=plan, version=plan.version, name=plan.name, price_amount=plan.price_amount,
                currency=plan.currency, duration_days=plan.duration_days, benefits=[],
                entitlements=ACTIVATION_ENTITLEMENTS,
            )
        return plan


def ensure_activation_pending(member):
    """Register a new member directly into PENDING activation using the one internal plan."""
    if not _feature_enabled("memberships"):
        raise PlanUnavailable("Memberships are not available.", code="feature_disabled")
    eligible, reason = member_eligibility(member)
    if not eligible:
        raise NotEligible(_("Your account cannot activate yet."), code=reason)
    now = timezone.now()
    with transaction.atomic():
        member = _lock_member(member)
        current, queued = _current_and_queued(member, now)
        if current is not None or queued is not None:
            raise InvalidTransition("This account already has an access record.", code="already_active")
        existing = Subscription.objects.select_for_update().filter(member=member, status=S.PENDING).first()
        if existing and (existing.pending_until > now or has_open_manual_payment(existing)):
            return existing
        # The internal plan holds the single current fee. Provider revisions and already-issued
        # subscriptions retain their historical prices; choosing a provider never changes the fee.
        plan = ensure_activation_plan()
        subscription, created = _prepare_pending(member, plan, now, enforce_window=False)
        if created:
            record_business_event("membership.subscription.created", actor=member, target=subscription,
                                  metadata={"plan_code": plan.code, "price_amount": subscription.price_amount,
                                            "renewal": False})
        return subscription


class MembershipError(Exception):
    code = "membership_error"

    def __init__(self, message, *, code=None):
        super().__init__(message)
        if code:
            self.code = code


class NotAuthorized(MembershipError):
    code = "not_authorized"


class NotEligible(MembershipError):
    code = "not_eligible"


class PlanUnavailable(MembershipError):
    code = "plan_unavailable"


class InvalidTransition(MembershipError):
    code = "invalid_transition"


class RenewalNotAllowed(MembershipError):
    code = "renewal_not_allowed"


class PaymentVerificationError(MembershipError):
    code = "payment_not_verified"


def _feature_enabled(key):
    """Single gate the tests replace; live_payments is locked off in code."""
    return features.is_enabled(key)


# --- Authorization ---------------------------------------------------------------


def is_super_admin(user):
    User = get_user_model()
    return bool(user is not None and getattr(user, "is_authenticated", False) and user.is_active
                and user.is_superuser and user.role == User.Role.SUPER_ADMIN)


def can_manage_subscriptions(user):
    return is_super_admin(user) or bool(
        user is not None and getattr(user, "is_authenticated", False) and user.is_active and user.is_staff
        and user.has_perm("memberships.manage_memberships")
    )


def _deny(action, error, actor, target=None):
    record_security_event(
        "membership.action.denied", outcome=DENIED,
        actor=actor if getattr(actor, "is_authenticated", False) else None, target=target,
        metadata={"action": action, "reason": error.code},
    )


def member_eligibility(member, *, demo_waiver=False):
    """(eligible, reason). Only ACTIVE accounts that are identity-ready qualify: a sign-in
    mobile number, a username or a verified email (REG-02/REG-03,
    apps.accounts.access.identity_ready).

    ``demo_waiver=True`` also accepts an approved restricted-demo account
    (apps.accounts.access.email_verification_waived). Only read-only access
    decisions pass it; choosing or activating a membership, wallets, payments,
    payouts and advertiser actions never do, so they keep requiring a verified email.
    """
    from apps.accounts.access import email_verification_waived, identity_ready

    User = get_user_model()
    if member is None or not getattr(member, "is_authenticated", False):
        return False, "not_authenticated"
    if member.status != User.Status.ACTIVE or not member.is_active:
        return False, "account_inactive"
    if not identity_ready(member) and not (demo_waiver and email_verification_waived(member)):
        return False, "email_unverified"
    return True, "ok"


def new_payment_eligibility(member):
    """(eligible, reason) for STARTING a new paid membership, i.e. choosing a plan (including a
    renewal); choose_plan() applies it. PRD-01: on top of member_eligibility, the member must
    have a verified contact (a confirmed email address or, PAY-LIVE-01F-B, a mobile number
    verified by SMS), so a payer can always be reached. Deliberately NOT applied to a choice
    that already exists (getting its payment details, submitting its payment), when staff
    approve a payment already submitted, or to existing memberships: money already paid is
    never stranded and nobody loses access they have."""
    from apps.accounts.access import has_verified_contact

    eligible, reason = member_eligibility(member)
    if not eligible:
        return eligible, reason
    if not has_verified_contact(member):
        return False, "contact_unverified"
    return True, "ok"


# --- Plans -----------------------------------------------------------------------


def _clean_plan_values(values):
    values = dict(values)
    # PAY-01B: sensible commercial limits on top of the database's own checks
    # (price > 0, duration 1-3660 days). Prices are whole TZS.
    if "price_amount" in values:
        price = values["price_amount"]
        if isinstance(price, bool) or not isinstance(price, int) or price <= 0:
            raise ValidationError({"price_amount": _("Enter a price of at least TZS 1 in whole shillings.")})
        if price > settings.MEMBERSHIPS_MAX_PLAN_PRICE:
            raise ValidationError({"price_amount": _("The price cannot exceed TZS %(amount)s.")
                                                   % {"amount": f"{settings.MEMBERSHIPS_MAX_PLAN_PRICE:,}"}})
    if "duration_days" in values:
        days = values["duration_days"]
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= MAX_DURATION_DAYS:
            raise ValidationError({"duration_days": _("Enter a duration between 1 and %(days)s days.")
                                                    % {"days": MAX_DURATION_DAYS}})
    for key in ("name", "description"):
        if key in values:
            values[key] = (values[key] or "").strip()
    if "benefits" in values:
        values["benefits"] = [str(b).strip() for b in (values["benefits"] or []) if str(b).strip()]
    if "entitlements" in values:
        values["entitlements"] = list(dict.fromkeys(values["entitlements"] or []))
    return values


def _snapshot_version(plan, actor):
    return MembershipPlanVersion.objects.create(
        plan=plan, version=plan.version, name=plan.name, price_amount=plan.price_amount,
        currency=plan.currency, duration_days=plan.duration_days, benefits=list(plan.benefits),
        entitlements=list(plan.entitlements), created_by_id=getattr(actor, "pk", None),
    )


def create_plan(actor, *, code, **values):
    if not is_super_admin(actor):
        error = NotAuthorized(_("Only Super Administrators manage membership plans."))
        _deny("plan.create", error, actor)
        raise error
    unknown = set(values) - set(PLAN_EDITABLE)
    if unknown:
        raise ValidationError(f"Unknown plan fields: {sorted(unknown)}")
    with transaction.atomic():
        plan = MembershipPlan(code=code, **_clean_plan_values(values))
        plan.full_clean()
        plan.save()
        _snapshot_version(plan, actor)
        record_business_event(
            "membership.plan.created", actor=actor, target=plan,
            metadata={"code": plan.code, "price_amount": plan.price_amount, "duration_days": plan.duration_days},
        )
    return plan


def update_plan(actor, plan, changes, *, expected_version=None):
    """Edit a plan. Commercial terms create a new immutable version; existing
    subscriptions (including pending choices and payment claims) keep their own
    snapshots. ``expected_version`` (the version the editor saw) refuses an edit of
    terms that another administrator changed in the meantime."""
    if not is_super_admin(actor):
        error = NotAuthorized(_("Only Super Administrators manage membership plans."))
        _deny("plan.update", error, actor, plan)
        raise error
    unknown = set(changes) - set(PLAN_EDITABLE)
    if unknown:
        raise ValidationError(f"These plan fields cannot be changed: {sorted(unknown)}")
    with transaction.atomic():
        plan = MembershipPlan.objects.select_for_update().get(pk=plan.pk)
        if plan.status == MembershipPlan.Status.ARCHIVED:
            raise PlanUnavailable("Archived plans cannot be edited.")
        if expected_version is not None and plan.version != expected_version:
            raise PlanUnavailable("Another administrator changed this plan's terms. Reload it and try again.",
                                  code="stale_edit")
        changes = _clean_plan_values(changes)
        before = {name: getattr(plan, name) for name in changes}
        for name, value in changes.items():
            setattr(plan, name, value)
        plan.full_clean()
        changed = sorted(name for name in changes if getattr(plan, name) != before[name])
        if not changed:
            return plan
        terms_changed = any(name in PLAN_TERMS for name in changed)
        if terms_changed:
            plan.version += 1
        plan.save()
        if terms_changed:
            _snapshot_version(plan, actor)
        record_business_event(
            "membership.plan.updated", actor=actor, target=plan,
            metadata={"fields": changed, "version": plan.version,
                      "price_amount": plan.price_amount, "new_version": terms_changed},
        )
    return plan


def set_plan_status(actor, plan, status):
    if not is_super_admin(actor):
        error = NotAuthorized(_("Only Super Administrators manage membership plans."))
        _deny("plan.status", error, actor, plan)
        raise error
    if status not in MembershipPlan.Status.values:
        raise ValidationError(_("Unknown plan status."))
    with transaction.atomic():
        plan = MembershipPlan.objects.select_for_update().get(pk=plan.pk)
        if plan.status == status:
            return plan
        if plan.status == MembershipPlan.Status.ARCHIVED:
            raise PlanUnavailable("Archived plans cannot be reactivated.")
        old = plan.status
        plan.status = status
        plan.save(update_fields=["status", "updated_at"])
        record_business_event("membership.plan.status_changed", actor=actor, target=plan,
                              metadata={"from_status": old, "to_status": status})
    return plan


# --- Choosing a plan (pending subscription) ---------------------------------------


def _lock_member(member):
    """Serialize all membership changes for one member."""
    return get_user_model().objects.select_for_update().get(pk=member.pk)


def _current_and_queued(member, now):
    live = list(Subscription.objects.filter(member=member, status__in=[S.ACTIVE, S.SUSPENDED],
                                            expires_at__gt=now).order_by("starts_at"))
    current = next((s for s in live if s.starts_at <= now), None)
    queued = next((s for s in live if s.starts_at > now), None)
    return current, queued


def _new_pending(member, plan, now, renewal_of):
    version = plan.versions.get(version=plan.version)
    return Subscription.objects.create(
        member=member, plan=plan, plan_version=version, plan_name=version.name,
        price_amount=version.price_amount, currency=version.currency, duration_days=version.duration_days,
        benefits=list(version.benefits), entitlements=list(version.entitlements),
        pending_until=now + timedelta(days=settings.MEMBERSHIPS_PENDING_DAYS), renewal_of=renewal_of,
    )


def _prepare_pending(member, plan, now, *, enforce_window):
    """Inside a transaction with the member locked."""
    current, queued = _current_and_queued(member, now)
    if current is not None and current.status == S.SUSPENDED:
        raise NotEligible(_("Your membership is suspended."), code="membership_suspended")
    if queued is not None:
        raise RenewalNotAllowed("A renewal is already scheduled.", code="already_renewed")
    if current is not None and enforce_window:
        window = timedelta(days=settings.MEMBERSHIPS_RENEWAL_WINDOW_DAYS)
        if current.expires_at - now > window:
            raise RenewalNotAllowed(
                _("Renewal opens %(days)s days before your membership ends.")
                % {"days": settings.MEMBERSHIPS_RENEWAL_WINDOW_DAYS},
                code="too_early")
    existing = Subscription.objects.select_for_update().filter(member=member, status=S.PENDING).first()
    if existing is not None:
        if existing.plan_version_id == plan.versions.get(version=plan.version).pk and existing.pending_until > now:
            return existing, False
        if has_open_manual_payment(existing):
            raise NotEligible(_("A payment for your current choice is being verified."), code="payment_under_review")
        _transition(existing, S.CANCELLED, actor=None, now=now, reason=R.REPLACED, audit_actor=member)
    return _new_pending(member, plan, now, renewal_of=current), True


def choose_plan(member, plan):
    """A member selects a plan: creates (or returns) their PENDING subscription."""
    try:
        if not _feature_enabled("memberships"):
            raise PlanUnavailable("Memberships are not available.", code="feature_disabled")
        eligible, reason = new_payment_eligibility(member)  # PRD-01: a verified contact first.
        if not eligible:
            raise NotEligible(_("Your account cannot take a membership yet."), code=reason)
        now = timezone.now()
        with transaction.atomic():
            member = _lock_member(member)
            plan = MembershipPlan.objects.get(pk=plan.pk)
            if not plan.purchasable:
                raise PlanUnavailable("This plan is not available.")
            subscription, created = _prepare_pending(member, plan, now, enforce_window=True)
            if created:
                record_business_event(
                    "membership.subscription.created", actor=member, target=subscription,
                    metadata={"plan_code": plan.code, "price_amount": subscription.price_amount,
                              "renewal": subscription.renewal_of_id is not None},
                )
        return subscription
    except MembershipError as error:
        _deny("subscription.choose", error, member)
        raise


# --- Transitions -----------------------------------------------------------------

AUDIT_ACTIONS = {
    S.ACTIVE: "membership.subscription.activated",
    S.CANCELLED: "membership.subscription.cancelled",
    S.SUSPENDED: "membership.subscription.suspended",
    S.EXPIRED: "membership.subscription.expired",
}
ALLOWED = {
    S.PENDING: {S.ACTIVE, S.CANCELLED},
    S.ACTIVE: {S.SUSPENDED, S.EXPIRED, S.CANCELLED},
    S.SUSPENDED: {S.ACTIVE, S.EXPIRED, S.CANCELLED},
}


def has_open_manual_payment(subscription):
    """PAY-01: a manual payment claim for this choice awaits staff verification. Such a
    choice is never replaced, cancelled or expired underneath the claim: the member
    may have paid, and only the reviewer's decision may close it."""
    return subscription.manual_payments.filter(status="PENDING_VERIFICATION").exists()


def _transition(subscription, new_status, *, actor, now, reason="", audit_actor=None, metadata=None,
                extra_fields=(), notify=True):
    """Apply one state change (one UPDATE, with any ``extra_fields`` already set on
    the instance) and its audit event. Caller holds the row lock. ``notify=False``
    (PAY-LIVE-01D cascades only): audited, but the member hears once, from the main change."""
    old = subscription.status
    if new_status not in ALLOWED.get(old, set()):
        raise InvalidTransition(f"A {old.lower()} subscription cannot become {new_status.lower()}.")
    if old == S.PENDING and new_status == S.CANCELLED and has_open_manual_payment(subscription):
        raise InvalidTransition("A payment for this membership choice is awaiting verification. Approve or "
                                "reject it first.", code="payment_under_review")
    subscription.status = new_status
    fields = ["status", "updated_at", *extra_fields]
    if new_status == S.CANCELLED:
        subscription.cancelled_at, subscription.cancellation_reason = now, reason
        fields += ["cancelled_at", "cancellation_reason"]
    elif new_status == S.SUSPENDED:
        subscription.suspended_at, subscription.suspension_reason = now, reason
        fields += ["suspended_at", "suspension_reason"]
    elif new_status == S.EXPIRED:
        subscription.expired_at = now
        fields += ["expired_at"]
    subscription.save(update_fields=fields)
    action = AUDIT_ACTIONS[new_status]
    if old == S.SUSPENDED and new_status == S.ACTIVE:
        action = "membership.subscription.reinstated"
    record_business_event(
        action, actor=audit_actor if audit_actor is not None else actor, target=subscription,
        metadata={"from_status": old, "to_status": new_status, "reason": reason or "",
                  "plan_code": subscription.plan.code, **(metadata or {})},
    )
    if notify:
        _notify_member(subscription, old, new_status, reason)
    return subscription


def _notify_member(subscription, old, new, reason):
    """In-app notice (and for important changes an email) for the member, in the same
    transaction as the change. Members' own actions (cancelling or replacing a choice)
    are not notified; reasons for suspension or cancellation are never stated."""
    from apps.notifications import inbox

    # UI-DASH-03: English source templates (gettext_noop) and plain values; the inbox shows them in
    # the reader's language. The stored and emailed text is the English rendering, as before.
    # Dates are passed as datetimes so each reader sees the month in their own language.
    params = {"plan": subscription.plan_name, "end": subscription.expires_at or ""}
    notice = None
    if new == S.ACTIVE and old == S.SUSPENDED:
        notice = ("reinstated", N_("Your {plan} membership was reinstated"),
                  N_("Access is restored until {end}."), False)
    elif new == S.ACTIVE and subscription.activation_source == Subscription.Source.COMPLIMENTARY:
        # PAY-LIVE-01E: a production grant is complimentary access, not a demonstration.
        message = (N_("You have demonstration access until {end}. No payment was taken and nothing renews "
                      "automatically.") if settings.RESTRICTED_DEMO_MODE else
                   N_("You have complimentary access until {end}. No payment was taken and nothing renews "
                      "automatically."))
        notice = ("complimentary", N_("Complimentary {plan} membership granted"), message, True)
    elif new == S.ACTIVE and subscription.activation_source == Subscription.Source.EXTENSION:
        notice = ("extended", N_("Your {plan} membership was extended"),
                  N_("Access now continues until {end}. No payment was taken and nothing renews automatically."),
                  True)
    elif new == S.ACTIVE:
        if subscription.starts_at <= timezone.now():
            message = N_("Access runs until {end}.")
        else:
            message = N_("Access runs from {start} until {end}.")
            params["start"] = subscription.starts_at
        notice = ("activated", N_("Your {plan} membership is active"), message, True)
    elif new == S.SUSPENDED:
        notice = ("suspended", N_("Your {plan} membership was suspended"),
                  N_("Access is paused. Contact ClipCash if you think this is a mistake."), True)
    elif new == S.EXPIRED:
        notice = ("expired", N_("Your {plan} membership has ended"),
                  N_("Membership content is no longer available. Nothing renews automatically."), True)
    elif new == S.CANCELLED and old == S.PENDING and reason == R.UNPAID_TIMEOUT:
        notice = ("choice_expired", N_("Your {plan} membership choice expired"),
                  N_("It was not activated in time. You can choose a plan again at any time."), False)
    elif new == S.CANCELLED and old in (S.ACTIVE, S.SUSPENDED):
        notice = ("cancelled", N_("Your {plan} membership was cancelled"),
                  N_("Access has ended. Contact ClipCash if you have questions."), True)
    if notice is None:
        return
    event, title, message, email = notice
    inbox.notify(subscription.member, f"membership.{event}", category=inbox.Category.MEMBERSHIP, title=title,
                 message=message, params=params,
                 link=inbox.link_to("memberships:subscription_detail", subscription.pk),
                 dedupe_key=f"membership.{event}:{subscription.pk}:{old}", email=email)


def send_expiry_reminders(now=None, limit=500):
    """Remind members MEMBERSHIPS_EXPIRY_REMINDER_DAYS before an active membership ends,
    unless a renewal is already scheduled. Once per membership (event key), so the job
    may run any number of times. Never renews, charges or changes anything."""
    from apps.notifications import inbox

    days = settings.MEMBERSHIPS_EXPIRY_REMINDER_DAYS
    if days <= 0:
        return 0
    now = now or timezone.now()
    due = (Subscription.objects.select_related("member")
           .filter(status=S.ACTIVE, starts_at__lte=now, expires_at__gt=now,
                   expires_at__lte=now + timedelta(days=days))
           .order_by("expires_at")[:limit])
    sent = 0
    for subscription in due:
        renewal = Subscription.objects.filter(member_id=subscription.member_id, status=S.ACTIVE,
                                              starts_at__gte=subscription.expires_at).exists()
        if renewal:
            continue
        sent += inbox.notify(
            subscription.member, "membership.expiring", category=inbox.Category.MEMBERSHIP,
            title=N_("Your {plan} membership ends soon"),
            message=N_("Access ends on {end}. Nothing renews automatically; you can choose a plan when you are "
                       "ready."),
            params={"plan": subscription.plan_name, "end": subscription.expires_at},
            link=inbox.link_to("memberships:mine"), dedupe_key=f"membership.expiring:{subscription.pk}", email=True)
    return sent


def _activate(subscription, *, source, payment_reference, amount_paid, actor, now, period=None, note=None,
              honour_quote=False):
    """PENDING -> ACTIVE. Caller holds the member and subscription locks.

    ``honour_quote`` (manual payments only): the member paid the quoted price while the
    choice was still open and the plan available, so the snapshot terms are honoured even
    if verification finishes after ``pending_until`` or after the plan was withdrawn."""
    if subscription.status != S.PENDING:
        raise InvalidTransition("Only pending subscriptions can be activated.", code="not_pending")
    if subscription.pending_until <= now and not honour_quote:
        raise InvalidTransition("This membership choice has expired.", code="choice_expired")
    if subscription.plan.status != MembershipPlan.Status.ACTIVE and not honour_quote:
        raise PlanUnavailable("The plan is no longer available.")
    eligible, reason = member_eligibility(subscription.member)
    if not eligible:
        raise NotEligible(_("The member's account is not eligible."), code=reason)
    latest_end = (Subscription.objects.filter(member=subscription.member, status__in=[S.ACTIVE, S.SUSPENDED],
                                              expires_at__gt=now)
                  .aggregate(end=Max("expires_at"))["end"])
    start = max(now, latest_end) if latest_end else now
    subscription.starts_at = start
    subscription.expires_at = start + (period or timedelta(days=subscription.duration_days))
    subscription.activation_source = source
    subscription.payment_reference = payment_reference
    subscription.amount_paid = amount_paid
    subscription.activated_at = now
    subscription.activated_by_id = getattr(actor, "pk", None)
    extra_fields = ["starts_at", "expires_at", "activation_source", "payment_reference", "amount_paid",
                    "activated_at", "activated_by_id"]
    if note is not None:
        subscription.note = note
        extra_fields.append("note")
    # Activation data and the status change must be one UPDATE (database rule).
    return _transition(subscription, S.ACTIVE, actor=actor, now=now,
                       metadata={"source": source, "queued": start > now}, extra_fields=extra_fields)


# --- Payment integration boundary ----------------------------------------------------


@dataclass(frozen=True)
class VerifiedPayment:
    """
    A payment confirmed by a trusted source. Created ONLY by the future payments
    module (Phase 08) after verifying a provider webhook signature and/or
    querying the provider. ``verifier`` names a function registered with
    register_payment_verifier(), which re-confirms the payment before use.
    """

    verifier: str
    reference: str
    amount: int
    currency: str
    confirmed_at: datetime


PAYMENT_VERIFIERS = {}


def register_payment_verifier(name, verify):
    """Register ``verify(payment) -> bool``. No verifier exists in this phase."""
    PAYMENT_VERIFIERS[name] = verify


def activate_with_verified_payment(subscription_id, payment):
    try:
        if not _feature_enabled("live_payments"):
            raise PaymentVerificationError(_("Live payments are not enabled."), code="payments_disabled")
        if not isinstance(payment, VerifiedPayment):
            raise PaymentVerificationError(_("A VerifiedPayment is required."))
        verify = PAYMENT_VERIFIERS.get(payment.verifier)
        if verify is None:
            raise PaymentVerificationError(_("Unknown payment verifier."), code="unknown_verifier")
        if not payment.reference or len(payment.reference) > 100:
            raise PaymentVerificationError(_("A payment reference is required."))
        if verify(payment) is not True:
            raise PaymentVerificationError(_("The payment could not be verified."))
        now = timezone.now()
        with transaction.atomic():
            subscription = Subscription.objects.select_related("plan").get(pk=subscription_id)
            _lock_member(subscription.member)
            subscription = Subscription.objects.select_for_update().select_related("plan", "member").get(
                pk=subscription_id)
            if payment.currency != subscription.currency or payment.amount != subscription.price_amount:
                raise PaymentVerificationError(_("The payment amount does not match the quoted price."),
                                               code="amount_mismatch")
            if Subscription.objects.filter(payment_reference=payment.reference).exists():
                raise PaymentVerificationError(_("This payment reference was already used."),
                                               code="duplicate_reference")
            return _activate(subscription, source=Subscription.Source.PAYMENT,
                             payment_reference=payment.reference, amount_paid=payment.amount,
                             actor=None, now=now)
    except IntegrityError as error:
        rejection = PaymentVerificationError(_("The activation conflicted with an existing record."),
                                             code="conflict")
        _record_activation_rejection(subscription_id, rejection)
        raise rejection from error
    except MembershipError as error:
        _record_activation_rejection(subscription_id, error)
        raise


MANUAL_REFERENCE_PREFIX = "AIRTEL-LIPA:"


def activate_with_manual_payment(subscription, *, reference_key, amount, actor, submitted_at, now, method="AIRTEL_LIPA"):
    """PAY-01: activate a PENDING subscription after staff verified a manual provider
    payment in the official provider business records.

    Called ONLY by apps.payments.manual.approve(), inside its transaction, with the member,
    the claim and ``subscription`` locked, after the reviewer's permission, the exact
    amount and the reference were checked and the fee was posted to the real ledger.
    Requires the manual_membership_payments feature. The activation's payment reference
    is unique in the database, so one provider receipt can activate one membership."""
    if not _feature_enabled("manual_membership_payments"):
        raise PaymentVerificationError(_("Manual membership payments are not enabled."), code="payments_disabled")
    if amount != subscription.price_amount or subscription.currency != "TZS":
        raise PaymentVerificationError(_("The payment amount does not match the quoted price."), code="amount_mismatch")
    from apps.payments.manual import activation_reference

    payment_reference = activation_reference(method, reference_key)
    if Subscription.objects.filter(payment_reference=payment_reference).exists():
        raise PaymentVerificationError(_("This payment reference was already used."), code="duplicate_reference")
    return _activate(subscription, source=Subscription.Source.PAYMENT, payment_reference=payment_reference,
                     amount_paid=amount, actor=actor, now=now,
                     honour_quote=submitted_at < subscription.pending_until)


def _record_activation_rejection(subscription_id, error):
    record_security_event(
        "membership.activation.rejected", outcome=DENIED if isinstance(error, PaymentVerificationError) else FAILURE,
        actor=None, metadata={"reason": error.code, "subscription": str(subscription_id)},
    )


# --- Complimentary grants (explicit, separately authorized policy) ---------------------


GRANT_REASON_MIN = 5
GRANT_REASON_MAX = 200  # Stored in Subscription.note.
GRANT_OPERATION_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
GRANT_IDEMPOTENCY_PREFIX = "membership.complimentary:"


GRANT_MODE_DEMO = "demo"
GRANT_MODE_PRODUCTION = "production"
PRODUCTION_GRANT_MAX_DAYS = 365  # PAY-LIVE-01E: the longest production complimentary grant.


def complimentary_grant_mode():
    """Which complimentary-grant policy applies here, or None (grants unavailable).

    * demo (owner decision D1): MEMBERSHIPS_COMPLIMENTARY_GRANTS_ENABLED inside a restricted
      demonstration; expiry within the plan's own length.
    * production (PAY-LIVE-01E): MEMBERSHIPS_PRODUCTION_COMPLIMENTARY_GRANTS_ENABLED outside a
      restricted demonstration; expiry within PRODUCTION_GRANT_MAX_DAYS.

    Each switch works only in its own kind of deployment, so neither can enable the other."""
    if settings.RESTRICTED_DEMO_MODE:
        return GRANT_MODE_DEMO if settings.MEMBERSHIPS_COMPLIMENTARY_GRANTS_ENABLED else None
    return GRANT_MODE_PRODUCTION if settings.MEMBERSHIPS_PRODUCTION_COMPLIMENTARY_GRANTS_ENABLED else None


def complimentary_grants_available():
    return complimentary_grant_mode() is not None


def can_grant_complimentary(user):
    return complimentary_grants_available() and is_super_admin(user)


def _grant_reason(reason):
    reason = " ".join(str(reason or "").split())
    if len(reason) < GRANT_REASON_MIN:
        raise ValidationError({"reason": _("Give a reason of at least %(n)s characters.") % {"n": GRANT_REASON_MIN}})
    if len(reason) > GRANT_REASON_MAX:
        raise ValidationError({"reason": _("Keep the reason to %(n)s characters or fewer.") % {"n": GRANT_REASON_MAX}})
    return reason


def _aware_expiry(expires_at):
    if not isinstance(expires_at, datetime) or timezone.is_naive(expires_at):
        raise ValidationError({"expires_at": _("Enter a complete date and time.")})
    return expires_at


def _grant_expiry(expires_at, plan, now, mode=GRANT_MODE_DEMO):
    if expires_at <= now:
        raise ValidationError({"expires_at": _("The expiry must be in the future.")})
    if mode == GRANT_MODE_PRODUCTION:
        if expires_at > now + timedelta(days=PRODUCTION_GRANT_MAX_DAYS):
            raise ValidationError({"expires_at": _("A complimentary membership can last at most %(days)s days from "
                                                   "now.") % {"days": PRODUCTION_GRANT_MAX_DAYS}})
        return expires_at
    if expires_at > now + timedelta(days=plan.duration_days):
        raise ValidationError({"expires_at": _("The expiry cannot be later than the plan's own length (%(days)s "
                                               "days from now).") % {"days": plan.duration_days}})
    return expires_at


GRANT_ACTION = "membership.complimentary.granted"
OPERATION_CONFLICT = "This form was already used for a different grant. Reload the page and start again."


def _lock_operation(key, namespace="membership.complimentary"):
    """Serialize every grant (or, PAY-LIVE-01D, extension) that carries this retry key,
    whichever member or plan it names. A PostgreSQL transaction-level advisory lock: held
    until commit or rollback, shared by all processes and servers. Taken before any member
    lock (fixed order). DB-01: on MariaDB the same transaction-scoped lock is a locked row
    (apps.core.locking)."""
    if connection.vendor == "mysql":
        transaction_lock_mariadb(f"{namespace}:{key}")
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [key])


def _replayed_grant(key, *, actor, member, plan, expires_at, reason, now):
    """The grant a repeated operation already made, or None if the key is unused.

    The key belongs to exactly one request: same administrator, member, plan, expiry
    and reason. Anything else is a conflict, reported without describing the original.
    A replay never changes or re-creates the original grant, and it is returned only
    while that grant still gives access."""
    from apps.audit.models import AuditEvent

    event = AuditEvent.objects.filter(idempotency_key=key).first()
    if event is None:
        return None
    original = event.metadata
    same_request = (
        event.action == GRANT_ACTION and event.actor_id == actor.pk
        and original.get("member") == str(member.pk) and original.get("plan_code") == plan.code
        and original.get("reason") == reason
        and datetime.fromisoformat(original.get("expires_at", "")) == expires_at
    )
    if not same_request:
        raise InvalidTransition(OPERATION_CONFLICT, code="operation_conflict")
    subscription = Subscription.objects.select_for_update().get(pk=event.target_id)
    if not subscription.is_in_force(now):
        state = S(subscription.status).label.lower() if subscription.expires_at > now else "ended"
        raise InvalidTransition(f"This grant was already made with this form and is no longer active ({state}). "
                                f"Start a new grant to give access again.", code="grant_not_active")
    return subscription


def grant_complimentary(actor, member, plan, *, expires_at, reason, operation_id=""):
    """A Super Administrator grants a time-limited complimentary demo membership.

    No payment exists or is simulated: the subscription is activated with source
    COMPLIMENTARY, amount paid 0 and no payment reference (database-enforced), for
    exactly [now, expires_at). The member must be eligible under the normal rules
    and have no current, queued or suspended membership; a pending choice of the
    same plan is used, any other pending choice is left alone and the grant refused.
    ``operation_id`` (the form token) identifies one request: repeating it with the
    same inputs returns the original grant while it is active; anything else is refused.

    PAY-LIVE-01E: the same grant in production (complimentary_grant_mode), with the expiry
    bounded by PRODUCTION_GRANT_MAX_DAYS instead of the plan's length. In both modes a pending
    choice with a payment awaiting verification is never turned into a free membership, and
    nobody can grant to themselves.
    """
    try:
        mode = complimentary_grant_mode()
        if mode is None:
            raise NotAuthorized(_("Complimentary grants are disabled."), code="grants_disabled")
        if not is_super_admin(actor):
            raise NotAuthorized(_("Only Super Administrators can grant complimentary memberships."))
        if member is not None and member.pk == getattr(actor, "pk", None):
            raise NotAuthorized(_("You cannot grant a membership to yourself."), code="own_membership")
        if not _feature_enabled("memberships"):
            raise PlanUnavailable("Memberships are not available.", code="feature_disabled")
        if member is None or plan is None:
            raise ValidationError(_("Choose a member and a plan."))
        reason = _grant_reason(reason)
        expires_at = _aware_expiry(expires_at)
        operation_id = str(operation_id or "")
        if operation_id and not GRANT_OPERATION_RE.match(operation_id):
            raise ValidationError(_("Invalid operation id. Reload the page and try again."))
        key = GRANT_IDEMPOTENCY_PREFIX + operation_id if operation_id else None
        User = get_user_model()
        with transaction.atomic():
            if key:
                _lock_operation(key)  # Before the member lock: one order for every grant.
            member = _lock_member(member)  # Serializes every membership change for this member.
            now = timezone.now()
            plan = MembershipPlan.objects.get(pk=plan.pk)
            if key:
                replayed = _replayed_grant(key, actor=actor, member=member, plan=plan, expires_at=expires_at,
                                           reason=reason, now=now)
                if replayed is not None:
                    return replayed
            if member.role != User.Role.MEMBER:
                raise NotEligible(_("Complimentary memberships are for member accounts only."), code="not_a_member")
            eligible, why = member_eligibility(member)  # No demo waiver: activation needs a verified email.
            if not eligible:
                raise NotEligible(_("The member's account is not eligible."), code=why)
            if plan.status != MembershipPlan.Status.ACTIVE:
                raise PlanUnavailable("The plan is not active.")
            expires_at = _grant_expiry(expires_at, plan, now, mode)
            current, queued = _current_and_queued(member, now)
            if current is not None or queued is not None:
                raise NotEligible(_("This member already has a current or scheduled membership. It is left "
                                  "unchanged."), code="membership_exists")
            pending = Subscription.objects.select_for_update().filter(member=member, status=S.PENDING).first()
            if pending is not None and pending.pending_until <= now:
                # Already due for cancellation by process_expiry; apply the same outcome now.
                _transition(pending, S.CANCELLED, actor=None, now=now, reason=R.UNPAID_TIMEOUT)
                pending = None
            if pending is not None and has_open_manual_payment(pending):
                # The member may have paid for this choice: only the reviewer's decision closes it.
                raise InvalidTransition("The member has a payment for their plan choice awaiting verification. "
                                        "Approve or reject it first.", code="payment_under_review")
            if pending is not None and pending.plan_version_id != plan.versions.get(version=plan.version).pk:
                raise InvalidTransition(f"The member has a pending choice of another plan "
                                        f"({pending.plan_name}). It is left unchanged.",
                                        code="pending_choice_conflict")
            if pending is None:
                pending = _new_pending(member, plan, now, renewal_of=None)
                record_business_event(
                    "membership.subscription.created", actor=actor, target=pending,
                    metadata={"plan_code": plan.code, "price_amount": pending.price_amount, "renewal": False},
                )
            subscription = _activate(pending, source=Subscription.Source.COMPLIMENTARY, payment_reference="",
                                     amount_paid=0, actor=actor, now=now, period=expires_at - now, note=reason)
            event = record_business_event(
                GRANT_ACTION, actor=actor, target=subscription, idempotency_key=key,
                metadata={"member": str(member.pk), "plan_code": plan.code,
                          "starts_at": subscription.starts_at.isoformat(),
                          "expires_at": subscription.expires_at.isoformat(), "reason": reason,
                          "operation": operation_id, "mode": mode,
                          "duration_minutes": int((subscription.expires_at - subscription.starts_at)
                                                  .total_seconds() // 60),
                          "plan_version": subscription.plan_version.version, "amount_paid": 0},
            )
            # The audit layer treats a duplicate idempotency key as a replay and returns the
            # stored event. The operation lock makes that impossible here; if it ever happens,
            # this grant has no audit record of its own, so the whole transaction is undone.
            if event is None or event.target_id != str(subscription.pk):
                raise InvalidTransition(OPERATION_CONFLICT, code="operation_conflict")
            return subscription
    except IntegrityError as error:
        conflict = InvalidTransition("The grant conflicted with another membership change. Nothing was changed.",
                                     code="conflict")
        _deny("subscription.grant", conflict, actor, member)
        raise conflict from error
    except MembershipError as error:
        _deny("subscription.grant", error, actor, member)
        raise


# --- Cancellation, suspension, reinstatement -------------------------------------------


def _locked(subscription):
    return Subscription.objects.select_for_update().select_related("plan").get(pk=subscription.pk)


def cancel_pending(member, subscription):
    """A member withdraws their own unpaid choice."""
    try:
        if subscription.member_id != getattr(member, "pk", None):
            raise NotAuthorized(_("You can only cancel your own membership choice."))
        with transaction.atomic():
            subscription = _locked(subscription)
            if subscription.status != S.PENDING:
                raise InvalidTransition("Only pending choices can be cancelled here.")
            return _transition(subscription, S.CANCELLED, actor=member, now=timezone.now(),
                               reason=R.MEMBER_REQUEST)
    except MembershipError as error:
        _deny("subscription.cancel_pending", error, member, subscription)
        raise


ADMIN_REASONS = {R.ADMIN_REVIEW, R.POLICY_VIOLATION, R.FRAUD_SUSPECTED, R.REFUND, R.ACCOUNT_CLOSED,
                 R.MEMBER_REQUEST}


ADMIN_NOTE_MAX = 200


def _admin_note(note):
    """PAY-LIVE-01D: the administrator's own words, recorded in the audit event only (never
    shown to the member, whose notices never state reasons)."""
    return " ".join(str(note or "").split())[:ADMIN_NOTE_MAX]


def _admin_change(actor, subscription, new_status, reason, action, note=""):
    try:
        if not can_manage_subscriptions(actor):
            raise NotAuthorized(_("You are not allowed to manage subscriptions."))
        if subscription.member_id == getattr(actor, "pk", None):
            raise NotAuthorized(_("You cannot change your own membership."), code="own_membership")
        if new_status != S.ACTIVE and reason not in ADMIN_REASONS:
            raise ValidationError(_("A valid reason is required."))
        note = _admin_note(note)
        metadata = {"note": note} if note else None
        now = timezone.now()
        with transaction.atomic():
            # Same lock order as every other membership change: member, then subscription.
            _lock_member(subscription.member)
            subscription = _locked(subscription)  # Decide on the locked row, never a stale copy.
            suspended_together_at = subscription.suspended_at  # Before reinstating: which extensions followed it.
            if new_status == S.ACTIVE:
                if subscription.status != S.SUSPENDED:
                    raise InvalidTransition("Only suspended subscriptions can be reinstated.")
                if subscription.expires_at <= now:
                    return _transition(subscription, S.EXPIRED, actor=actor, now=now, metadata=metadata)
                eligible, why = member_eligibility(subscription.member)
                if not eligible:  # PAY-LIVE-01D: never restore access to an ineligible account.
                    raise NotEligible(_("The member's account is not eligible, so access cannot be restored."),
                                      code=why)
            was_live = subscription.status in (S.ACTIVE, S.SUSPENDED)
            result = _transition(subscription, new_status, actor=actor, now=now, reason=reason, metadata=metadata)
            if was_live:
                _cascade_to_extensions(result, new_status, actor=actor, now=now, reason=reason, note=note,
                                       suspended_together_at=suspended_together_at)
            return result
    except MembershipError as error:
        _deny(action, error, actor, subscription)
        raise


def _cascade_to_extensions(subscription, new_status, *, actor, now, reason, note, suspended_together_at):
    """PAY-LIVE-01D: an administrator's revocation also covers the member's later
    administrative extensions, so a scheduled extension can never restore access after a
    cancellation or bypass a suspension when the revoked period ends. Same transaction,
    member already locked; each extension gets its own audited transition (rows are kept).

    * cancelled: later extensions (active or suspended) are cancelled with the same reason;
    * suspended: later active extensions are suspended with the same reason and time;
    * reinstated: only the later extensions suspended together with this period (same
      suspension time) are reinstated; any suspended separately stay suspended.

    Paid renewals and other non-extension periods are never changed here, and nothing
    is refunded, reversed or deleted. Only transitions the guard triggers already allow
    are used (ACTIVE <-> SUSPENDED, ACTIVE/SUSPENDED -> CANCELLED)."""
    if new_status == S.CANCELLED:
        statuses = [S.ACTIVE, S.SUSPENDED]
    elif new_status == S.SUSPENDED:
        statuses = [S.ACTIVE]
    elif new_status == S.ACTIVE and suspended_together_at is not None:
        statuses = [S.SUSPENDED]
    else:
        return []
    later = (Subscription.objects.select_for_update().select_related("plan")
             .filter(member_id=subscription.member_id, activation_source=Subscription.Source.EXTENSION,
                     status__in=statuses, starts_at__gte=subscription.expires_at, expires_at__gt=now)
             .exclude(pk=subscription.pk).order_by("starts_at"))
    if new_status == S.ACTIVE:
        later = later.filter(suspended_at=suspended_together_at)
    metadata = {"cascade_of": str(subscription.pk), **({"note": note} if note else {})}
    return [_transition(extension, new_status, actor=actor, now=now, reason=reason, metadata=metadata,
                        notify=False) for extension in later]


def suspend(actor, subscription, reason, note=""):
    return _admin_change(actor, subscription, S.SUSPENDED, reason, "subscription.suspend", note)


def reinstate(actor, subscription, note=""):
    """SUSPENDED -> ACTIVE; the period is not extended (time kept running). An ended period
    becomes EXPIRED instead, and an ineligible account is refused."""
    return _admin_change(actor, subscription, S.ACTIVE, "", "subscription.reinstate", note)


def cancel(actor, subscription, reason, note=""):
    """Administrator cancellation: immediate; no automatic refund and no ledger reversal."""
    return _admin_change(actor, subscription, S.CANCELLED, reason, "subscription.cancel", note)


# --- Administrative extension (PAY-LIVE-01D) ------------------------------------------------

EXTENSION_MIN_DAYS = 1
EXTENSION_MAX_DAYS = 365
EXTENSION_ACTION = "membership.subscription.extended"
EXTENSION_IDEMPOTENCY_PREFIX = "membership.extension:"
EXTENSION_LOCK_NAMESPACE = "membership.extension"
EXTENSION_CONFLICT = "This form was already used for a different extension. Reload the page and start again."
EXTENSION_STALE = ("This membership changed after you opened the page (another administrator may have extended or "
                   "changed it). Nothing was changed; reload the page and review it again.")


def can_extend_memberships(user):
    return is_super_admin(user)


def live_periods(member, now=None):
    """The member's ACTIVE or SUSPENDED periods that have not ended, oldest first."""
    now = now or timezone.now()
    return list(Subscription.objects.filter(member=member, status__in=[S.ACTIVE, S.SUSPENDED], expires_at__gt=now)
                .order_by("starts_at"))


def membership_end(member, now=None):
    """When the member's access currently ends (the last live period's expiry), or None."""
    periods = live_periods(member, now)
    return max(p.expires_at for p in periods) if periods else None


def _extension_days(days):
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 0
    if not EXTENSION_MIN_DAYS <= days <= EXTENSION_MAX_DAYS:
        raise ValidationError({"days": _("Choose between %(min)s and %(max)s days.")
                                       % {"min": EXTENSION_MIN_DAYS, "max": EXTENSION_MAX_DAYS}})
    return days


def _replayed_extension(key, *, actor, subscription, days, reason):
    """The extension a repeated submission of the same form already made, or None. The key
    belongs to exactly one request (administrator, membership, days, reason)."""
    from apps.audit.models import AuditEvent

    event = AuditEvent.objects.filter(idempotency_key=key).first()
    if event is None:
        return None
    original = event.metadata
    if not (event.action == EXTENSION_ACTION and event.actor_id == actor.pk
            and original.get("extended_subscription") == str(subscription.pk)
            and original.get("days") == days and original.get("reason") == reason):
        raise InvalidTransition(EXTENSION_CONFLICT, code="operation_conflict")
    return Subscription.objects.get(pk=event.target_id)


def extend(actor, subscription, *, days, reason, operation_id, expected_end):
    """A Super Administrator extends a member's current membership by ``days``.

    Activated periods are immutable (database guards), so the extension is its own period,
    appended immediately after the member's last live period: same plan, plan version and
    entitlements as ``subscription``, activation source EXTENSION, amount paid 0, no payment
    reference, and no ledger, wallet or payment record. Nothing about the original period or
    any payment changes.

    Only an ACTIVE membership that is in force now, of an eligible account with no suspended
    period and no open plan choice, can be extended. ``expected_end`` is the access end the
    administrator reviewed; if it changed meanwhile (another administrator acted), nothing is
    done. ``operation_id`` (the form token) makes a repeated submission return the original
    extension instead of adding another. Returns (extension subscription, created)."""
    try:
        if not can_extend_memberships(actor):
            raise NotAuthorized(_("Only Super Administrators can extend memberships."))
        if subscription.member_id == getattr(actor, "pk", None):
            raise NotAuthorized(_("You cannot change your own membership."), code="own_membership")
        if not _feature_enabled("memberships"):
            raise PlanUnavailable("Memberships are not available.", code="feature_disabled")
        days = _extension_days(days)
        reason = _grant_reason(reason)
        operation_id = str(operation_id or "")
        if not GRANT_OPERATION_RE.match(operation_id):
            raise ValidationError({"operation": _("The form expired. Reload the page and try again.")})
        key = EXTENSION_IDEMPOTENCY_PREFIX + operation_id
        with transaction.atomic():
            _lock_operation(key, EXTENSION_LOCK_NAMESPACE)  # Before the member lock: one order.
            member = _lock_member(subscription.member)
            subscription = _locked(subscription)
            replayed = _replayed_extension(key, actor=actor, subscription=subscription, days=days, reason=reason)
            if replayed is not None:
                return replayed, False
            now = timezone.now()
            if not subscription.is_in_force(now):
                raise InvalidTransition("Only an active membership that is in force now can be extended.",
                                        code="not_in_force")
            eligible, why = member_eligibility(member)
            if not eligible:
                raise NotEligible(_("The member's account is not eligible."), code=why)
            periods = live_periods(member, now)
            if any(p.status == S.SUSPENDED for p in periods):
                raise InvalidTransition("This member has a suspended period. Resolve it before extending.",
                                        code="suspended_period")
            if Subscription.objects.filter(member=member, status=S.PENDING).exists():
                raise InvalidTransition("This member has a plan choice waiting for payment. Resolve it before "
                                        "extending.", code="pending_choice")
            previous_end = max(p.expires_at for p in periods)
            if _parse_moment(expected_end) != previous_end:
                raise InvalidTransition(EXTENSION_STALE, code="stale_extension")
            # Inserted PENDING and activated in the same transaction (the only path the guards allow),
            # with the original period's terms.
            pending = Subscription.objects.create(
                member=member, plan_id=subscription.plan_id, plan_version_id=subscription.plan_version_id,
                plan_name=subscription.plan_name, price_amount=subscription.price_amount,
                currency=subscription.currency, duration_days=days, benefits=list(subscription.benefits),
                entitlements=list(subscription.entitlements),
                pending_until=now + timedelta(days=settings.MEMBERSHIPS_PENDING_DAYS))
            record_business_event("membership.subscription.created", actor=actor, target=pending,
                                  metadata={"plan_code": subscription.plan.code, "amount_paid": 0,
                                            "renewal": False, "extension_of": str(subscription.pk)})
            extension = _activate(pending, source=Subscription.Source.EXTENSION, payment_reference="", amount_paid=0,
                                  actor=actor, now=now, period=timedelta(days=days), note=reason, honour_quote=True)
            if extension.starts_at != previous_end:  # Appended exactly, never overlapping or leaving a gap.
                raise InvalidTransition(EXTENSION_STALE, code="stale_extension")
            event = record_business_event(
                EXTENSION_ACTION, actor=actor, target=extension, idempotency_key=key,
                metadata={"member": str(member.pk), "extended_subscription": str(subscription.pk),
                          "plan_code": subscription.plan.code, "days": days, "reason": reason,
                          "previous_expires_at": previous_end.isoformat(),
                          "new_expires_at": extension.expires_at.isoformat(),
                          "adjustment": "administrative_non_payment", "amount_paid": 0, "operation": operation_id},
            )
            if event is None or event.target_id != str(extension.pk):
                raise InvalidTransition(EXTENSION_CONFLICT, code="operation_conflict")
            return extension, True
    except IntegrityError as error:
        conflict = InvalidTransition("The extension conflicted with another membership change. Nothing was changed.",
                                     code="conflict")
        _deny("subscription.extend", conflict, actor, subscription)
        raise conflict from error
    except MembershipError as error:
        _deny("subscription.extend", error, actor, subscription)
        raise


def _parse_moment(value):
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None


# --- Expiry (background job) ---------------------------------------------------------


def process_expiry(now=None, limit=500):
    """Expire ended periods and cancel unpaid choices. Idempotent and safe to run
    concurrently (rows are claimed with SKIP LOCKED)."""
    now = now or timezone.now()
    counts = {"expired": 0, "cancelled": 0}
    with transaction.atomic():
        due = (Subscription.objects.select_for_update(skip_locked=True).select_related("plan")
               .filter(status__in=[S.ACTIVE, S.SUSPENDED], expires_at__lte=now).order_by("expires_at")[:limit])
        for subscription in due:
            _transition(subscription, S.EXPIRED, actor=None, now=now)
            counts["expired"] += 1
        # Choices with a payment awaiting verification stay open until the reviewer decides.
        stale = (Subscription.objects.select_for_update(skip_locked=True).select_related("plan")
                 .filter(status=S.PENDING, pending_until__lte=now)
                 .exclude(manual_payments__status="PENDING_VERIFICATION")
                 .order_by("pending_until")[:limit])
        for subscription in stale:
            _transition(subscription, S.CANCELLED, actor=None, now=now, reason=R.UNPAID_TIMEOUT)
            counts["cancelled"] += 1
    return counts
