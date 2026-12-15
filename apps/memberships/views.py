from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from apps.accounts.access import DEMO_UNCONFIRMED_BLOCKED, VerifiedAccountRequiredMixin, demo_unconfirmed
from apps.core import features
from apps.core.features import feature_required

from . import services
from .access import current_subscription
from .entitlements import label
from .models import MembershipPlan, Subscription

MESSAGES = {
    "too_early": _("You can renew in the last %(n)s days of your membership.")
                 % {"n": settings.MEMBERSHIPS_RENEWAL_WINDOW_DAYS},
    "already_renewed": _("You already have a renewal scheduled."),
    "membership_suspended": _("Your membership is suspended. Please contact support."),
    "plan_unavailable": _("This plan is no longer available."),
    # PRD-03A: members reach plans without confirming anything; paying needs a confirmed address.
    "email_unverified": _("Before you buy a membership, confirm your email address: in My account, ask for a "
                          "confirmation link and open it. Do not pay anything until then."),
    "payment_under_review": _("A payment for your current choice is being verified. You can change plans after "
                              "it is approved or rejected."),
    # PRD-01: a mobile number cannot be verified while SMS is unavailable.
    "contact_unverified": _("Before you buy a membership, add an email address in My account and open the "
                            "confirmation link we send. Do not pay anything until then."),
    # PAY-LIVE-01F-B: once SMS verification exists, a member with a mobile number can verify it instead.
    "contact_unverified_sms": _("Before you buy a membership, verify your mobile number (or confirm an email "
                                "address) in My account. Do not pay anything until then."),
}


def payment_context():
    """PAY-LIVE-01C: everything member pages say about paying comes from one purchase state
    (apps.payments.manual.purchase_state), so no page can call purchases open and closed at once."""
    from apps.payments import manual

    state = manual.purchase_state()
    methods = (list(manual.active_instructions().values_list("provider_label", flat=True))
               if state == manual.PURCHASE_OPEN else [])
    return {"payments_available": features.is_enabled("live_payments"),
            "purchase_state": state, "payment_methods": methods,
            # PAY-01: real membership payments via Airtel Lipa, verified by staff.
            "manual_payments": state in (manual.PURCHASE_OPEN, manual.PURCHASE_UNPUBLISHED),
            "manual_payments_ready": state == manual.PURCHASE_OPEN,
            "purchase_open": purchase_open(state)}


def purchase_open(state=None):
    """PRD-04: may members choose (buy or renew) a plan? Only when a way to pay exists: approved manual
    payments with published payment details (not a restricted demo, no sandbox), or the sandbox
    simulation of an isolated test deployment. Otherwise plans can be browsed but not chosen, so
    nobody is left with a choice they cannot pay for. The choose endpoint and every page use this."""
    from apps.payments import manual

    return (state or manual.purchase_state()) in manual.PURCHASE_CHOOSABLE


def manual_payment_state(subscription):
    """The latest manual payment claim for a pending choice (open first), or None."""
    if subscription is None:
        return None
    claims = subscription.manual_payments.order_by("-created_at")
    return claims.filter(status="PENDING_VERIFICATION").first() or claims.first()


@method_decorator(feature_required("memberships"), name="dispatch")
class PlanListView(ListView):
    template_name = "memberships/plan_list.html"
    context_object_name = "plans"

    def get_queryset(self):
        return MembershipPlan.objects.filter(status=MembershipPlan.Status.ACTIVE, is_public=True)

    def get_context_data(self, **kwargs):
        # UI-06: read-only marker for the member's current plan card; no eligibility rule changes.
        user = self.request.user
        current = current_subscription(user) if user.is_authenticated else None
        context = super().get_context_data(**kwargs)
        plans = context.get("plans", ())
        return {**context, **payment_context(),
                "eligible_plan_count": len(plans),
                "current_plan_id": current.plan_id if current else None,
                "nav": "profile" if user.is_authenticated else ""}


@method_decorator(feature_required("memberships"), name="dispatch")
class PlanDetailView(DetailView):
    template_name = "memberships/plan_detail.html"
    context_object_name = "plan"
    slug_field = "code"
    slug_url_kwarg = "code"

    def get_queryset(self):
        return MembershipPlan.objects.filter(status=MembershipPlan.Status.ACTIVE, is_public=True)

    def get_context_data(self, **kwargs):
        from apps.accounts.services import email_change_available

        plan = self.object
        user = self.request.user
        return {**super().get_context_data(**kwargs), **payment_context(),
                "entitlement_labels": [label(code) for code in plan.entitlements],
                # PRD-01: members without a verified contact are offered to add an email instead.
                "email_change_available": user.is_authenticated and email_change_available(user),
                "nav": "profile" if user.is_authenticated else ""}


@method_decorator(feature_required("memberships"), name="dispatch")
class ChoosePlanView(VerifiedAccountRequiredMixin, View):
    """POST only: record the member's choice as a PENDING membership."""

    def post(self, request, code):
        plan = get_object_or_404(MembershipPlan, code=code, status=MembershipPlan.Status.ACTIVE, is_public=True)
        from apps.payments import manual

        if not purchase_open():  # PRD-04: no choice is recorded while no way to pay is open.
            messages.error(request, manual.PURCHASE_CLOSED_MESSAGE)
            return redirect("memberships:plan_detail", code=plan.code)
        try:
            subscription = services.choose_plan(request.user, plan)
        except services.MembershipError as error:
            message = MESSAGES.get(error.code, _("This membership cannot be selected right now."))
            if error.code == "email_unverified" and demo_unconfirmed(request.user):
                message = DEMO_UNCONFIRMED_BLOCKED  # Approved restricted-demo accounts: the demo's own wording.
            if error.code == "contact_unverified" and request.user.phone_number:
                from apps.accounts.phone_verification import sms_delivery_available

                if sms_delivery_available():
                    message = MESSAGES["contact_unverified_sms"]
            messages.error(request, message)
            return redirect("memberships:mine")
        if manual.purchase_state() == manual.PURCHASE_OPEN:
            messages.success(request, _("Your plan choice is saved. Pay the amount below, then submit the payment "
                                        "details."))
            return redirect("payments:manual_pay", subscription_id=subscription.pk)
        messages.success(request, _("Your membership choice is saved and waiting for payment."))
        return redirect("memberships:mine")


@method_decorator(feature_required("memberships"), name="dispatch")
class MyMembershipView(VerifiedAccountRequiredMixin, TemplateView):
    template_name = "memberships/my_membership.html"

    def get_context_data(self, **kwargs):
        now = timezone.now()
        mine = Subscription.objects.filter(member=self.request.user).select_related("plan")
        current = current_subscription(self.request.user, now)
        queued = mine.filter(status=Subscription.Status.ACTIVE, starts_at__gt=now).order_by("starts_at").first()
        pending = mine.filter(status=Subscription.Status.PENDING).first()
        renewal_opens = None
        if current is not None and queued is None:
            renewal_opens = current.expires_at - timedelta(days=settings.MEMBERSHIPS_RENEWAL_WINDOW_DAYS)
        return {
            **super().get_context_data(**kwargs), **payment_context(),
            "nav": "profile",
            "current": current, "queued": queued, "pending": pending,
            "pending_payment": manual_payment_state(pending),
            "history": mine.order_by("-created_at")[:50],
            "renewal_opens": renewal_opens, "renewal_open_now": renewal_opens is not None and renewal_opens <= now,
            "now": now,
        }


@method_decorator(feature_required("memberships"), name="dispatch")
class SubscriptionDetailView(VerifiedAccountRequiredMixin, DetailView):
    template_name = "memberships/subscription_detail.html"
    context_object_name = "subscription"

    def get_queryset(self):
        # Members only ever see their own records; anything else is a 404.
        return Subscription.objects.filter(member=self.request.user).select_related("plan")

    def get_context_data(self, **kwargs):
        pending = self.object if self.object.status == Subscription.Status.PENDING else None
        return {**super().get_context_data(**kwargs), **payment_context(),
                "nav": "profile",
                "pending_payment": manual_payment_state(pending),
                "entitlement_labels": [label(code) for code in self.object.entitlements]}


@method_decorator(feature_required("memberships"), name="dispatch")
class CancelPendingView(VerifiedAccountRequiredMixin, View):
    def post(self, request, pk):
        subscription = get_object_or_404(Subscription, pk=pk, member=request.user)
        try:
            services.cancel_pending(request.user, subscription)
            messages.success(request, _("Your pending membership choice was cancelled."))
        except services.MembershipError as error:
            messages.error(request, MESSAGES["payment_under_review"] if error.code == "payment_under_review"
                           else _("This membership can no longer be cancelled here."))
        return redirect("memberships:mine")
