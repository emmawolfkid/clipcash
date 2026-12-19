"""
Member dashboard read model (Phase 11).

Read-only: every figure comes from the owning domain service (memberships,
viewing, rewards, wallets, withdrawals, payments). Nothing here calculates a
balance, creates a record, or changes state. The test suite checks that
loading the dashboard writes nothing.

Query budget: each section uses a fixed number of bounded queries (counts and
aggregates, ``[:N]`` slices, select_related). Full histories stay on their own
paginated pages.

Money semantics are kept apart on purpose:
* wallet figures = the real ledger projection (TZS 0 in this phase);
* demo reward totals = simulated records, labelled "not withdrawable";
* sandbox payment figures = test records.
"""

from dataclasses import dataclass, field

from django.conf import settings

from django.db.models import Count, Q, Sum
from django.urls import reverse
from django.utils.translation import gettext as _

from apps.core import features

ACTIVITY_LIMIT = 50


@dataclass
class Activity:
    when: object
    kind: str
    text: str
    url: str = ""
    simulated: bool = False


@dataclass
class DashboardSummary:
    membership: dict = field(default_factory=dict)
    sponsored: dict = field(default_factory=dict)
    rewards: dict = field(default_factory=dict)
    wallet: dict = field(default_factory=dict)
    withdrawals: dict = field(default_factory=dict)
    payments: dict = field(default_factory=dict)
    referrals: dict = field(default_factory=dict)
    activity: list = field(default_factory=list)
    earnings_today: int = 0


def _membership(user):
    from apps.memberships.access import check_access
    from apps.memberships.models import Subscription

    if not features.is_enabled("memberships"):
        return {"enabled": False}
    decision = check_access(user)
    pending = (Subscription.objects.filter(member=user, status=Subscription.Status.PENDING)
               .order_by("-created_at").first())
    subscription = decision.subscription
    from apps.memberships.views import manual_payment_state, payment_context

    return {"enabled": True, "reason": decision.reason, "subscription": subscription, "pending": pending,
            "active": bool(decision), "email_verified": user.email_verified,
            # PAY-01: manual (Airtel Lipa) payment status for the pending choice.
            "pending_payment": manual_payment_state(pending),
            # REG-02: the latest staff decision on a payment (also in the inbox).
            "payment_decision": _latest_payment_decision(user), **payment_context()}


def _latest_payment_decision(user, days=30):
    from datetime import timedelta

    from django.utils import timezone

    from apps.payments.models import ManualMembershipPayment

    Status = ManualMembershipPayment.Status
    return (ManualMembershipPayment.objects.select_related("subscription")
            .filter(member=user, status__in=[Status.APPROVED, Status.REJECTED],
                    reviewed_at__gte=timezone.now() - timedelta(days=days))
            .order_by("-reviewed_at").first())


def _sponsored(user):
    from apps.viewing.models import WatchSession
    from apps.viewing.services import available_campaigns

    if not features.is_enabled("advertisers"):
        return {"enabled": False}
    from django.utils import timezone

    rows = available_campaigns(user)  # Bulk pre-filter (no N+1); authoritative checks happen on start.
    # UI-DASH-01: "today" starts at local midnight (TIME_ZONE); same verified outcome as the total.
    today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    verified = Q(outcome=WatchSession.Outcome.VERIFIED_EVIDENCE)
    counts = WatchSession.objects.filter(member=user).aggregate(
        today=Count("id", filter=verified & Q(finalized_at__gte=today)),
        verified=Count("id", filter=verified),
        review=Count("id", filter=Q(outcome=WatchSession.Outcome.SUSPICIOUS_REVIEW)),
        total=Count("id"))
    remaining_views = None
    from apps.memberships.access import check_access
    from apps.earnings import services as earnings
    decision = check_access(user)
    if decision and features.is_enabled("real_money_rewards"):
        limits = earnings.limits_for(decision.subscription.plan_id)
        if limits.views is not None:
            used, _amount = earnings.used_today(user, timezone.localdate())
            remaining_views = max(0, limits.views - used)
    return {"enabled": True, "available": len(rows), "top": rows[:3],
            "remaining_views": remaining_views, **counts}


def _rewards(user):
    from apps.rewards.models import DemoReward

    if not features.is_enabled("advertisers"):
        return {"enabled": False}
    S = DemoReward.Status
    totals = DemoReward.objects.filter(member=user).aggregate(
        qualified=Count("id", filter=Q(status=S.QUALIFIED)),
        reversed=Count("id", filter=Q(status=S.REVERSED)),
        rejected=Count("id", filter=Q(status=S.REJECTED)),
        simulated_total=Sum("amount", filter=Q(status=S.QUALIFIED), default=0))
    return {"enabled": True, **totals}


def _wallet(user):
    from apps.wallets import wallet_services

    eligibility = wallet_services.wallet_eligibility(user)
    wallet = wallet_services.wallet_for(user)
    balances = wallet_services.balances(wallet) if wallet else None  # Ledger projection only.
    earnings_today = 0
    if wallet and features.is_enabled("real_money_rewards"):
        from django.db.models import Sum
        from django.utils import timezone
        from apps.wallets.models import WalletTransaction

        today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        earnings_today = (WalletTransaction.objects.filter(
            wallet=wallet, category=WalletTransaction.Category.REWARD_CREDIT,
            direction=WalletTransaction.Direction.IN, created_at__gte=today,
        ).aggregate(total=Sum("amount"))["total"] or 0)
    return {"eligible": eligibility == "ok", "eligibility": eligibility, "wallet": wallet, "balances": balances,
            "earnings_today": earnings_today}


def _withdrawals(user):
    from apps.withdrawals import services as withdrawals
    from apps.withdrawals.models import DemoWithdrawal, PayoutBeneficiary

    decision = withdrawals.withdrawal_eligibility(user)
    destinations = PayoutBeneficiary.objects.filter(member=user, status=PayoutBeneficiary.Status.ACTIVE).count()
    return {"available": bool(decision), "reasons": decision.reasons,
            "messages": [withdrawals.ELIGIBILITY_MESSAGES.get(code, code) for code in decision.reasons[:3]],
            "destinations": destinations, "demos": DemoWithdrawal.objects.filter(member=user).count()}


def _payments(user):
    from apps.payments.models import PaymentIntent
    from apps.payments.providers import sandbox_active

    if not (sandbox_active() and getattr(settings, "SIMULATION_TOOLS_VISIBLE", False)):
        return {"sandbox": False}
    counts = PaymentIntent.objects.filter(payer=user).aggregate(
        total=Count("id"), settled=Count("id", filter=Q(status=PaymentIntent.Status.SETTLED)))
    return {"sandbox": True, **counts}


def _referrals(user):
    from apps.referrals.services import dashboard_summary

    return dashboard_summary(user)  # REF-01: read-only (never creates the code or a policy).


def member_summary(user):
    """Everything the dashboard home shows, read-only and bounded."""
    return DashboardSummary(membership=_membership(user), sponsored=_sponsored(user), rewards=_rewards(user),
                            wallet=_wallet(user), withdrawals=_withdrawals(user), payments=_payments(user),
                            referrals=_referrals(user), activity=member_activity(user, limit=6))


# --- Activity ---------------------------------------------------------------------------------


def member_activity(user, limit=ACTIVITY_LIMIT):
    """Safe, member-specific summaries built from the member's own domain records
    (never raw audit rows, reviewer notes, fingerprints or provider payloads).
    Each source is bounded; the merged list is sorted newest first."""
    from apps.memberships.models import Subscription
    from apps.payments.models import PaymentIntent
    from apps.rewards.models import DemoReward
    from apps.viewing.models import WatchSession
    from apps.wallets.models import Wallet, WalletRestriction
    from apps.withdrawals.models import DemoWithdrawal

    # UI-DASH-01: sentence frames are translated at request time (member_activity runs per
    # request, in the member's language); names and references stay as recorded data.
    items = []
    for sub in Subscription.objects.filter(member=user).order_by("-updated_at")[:limit]:
        items.append(Activity(sub.updated_at, "membership",
                              _("Membership %(plan)s: %(status)s")
                              % {"plan": sub.plan_name, "status": sub.get_status_display().lower()},
                              reverse("memberships:subscription_detail", args=[sub.pk])
                              if features.is_enabled("memberships") else ""))
    sessions = (WatchSession.objects.select_related("campaign").filter(member=user, finalized_at__isnull=False)
                .order_by("-finalized_at")[:limit])
    for session in sessions:
        items.append(Activity(session.finalized_at, "viewing",
                              _("%(campaign)s: %(outcome)s")
                              % {"campaign": session.campaign.name, "outcome": session.get_outcome_display()},
                              reverse("viewing:session", args=[session.pk]) if features.is_enabled("advertisers")
                              else ""))
    rewards = (DemoReward.objects.select_related("campaign").filter(member=user)
               .order_by("-decided_at")[:limit])
    for reward in rewards:
        when = reward.reversed_at or reward.decided_at
        text = _("%(campaign)s: %(status)s") % {"campaign": reward.campaign.name, "status": reward.get_status_display()}
        if reward.amount:
            text += " " + _("(TZS %(amount)s, simulated)") % {"amount": reward.amount}
        items.append(Activity(when, "reward", text, reverse("rewards:history") if features.is_enabled("advertisers")
                              else "", simulated=True))
    for intent in PaymentIntent.objects.filter(payer=user).order_by("-updated_at")[:limit]:
        items.append(Activity(intent.updated_at, "payment",
                              _("Sandbox payment %(reference)s: %(status)s")
                              % {"reference": intent.reference, "status": intent.get_status_display().lower()},
                              reverse("payments:intent", args=[intent.pk]), simulated=True))
    wallet = Wallet.objects.filter(member=user).first()
    if wallet is not None:
        items.append(Activity(wallet.created_at, "wallet", _("Wallet opened"), reverse("wallets:wallet")))
        for restriction in WalletRestriction.objects.filter(wallet=wallet).order_by("-updated_at")[:limit]:
            # Reasons and reviewer identities are staff-only; members see the state.
            text = (_("Wallet lifted") if restriction.status == WalletRestriction.Status.LIFTED
                    else _("Wallet placed under review"))
            items.append(Activity(restriction.updated_at, "wallet", text, reverse("wallets:wallet")))
    for demo in DemoWithdrawal.objects.filter(member=user).order_by("-updated_at")[:limit]:
        items.append(Activity(demo.updated_at, "withdrawal",
                              _("%(reference)s: %(status)s")
                              % {"reference": demo.reference, "status": demo.get_status_display()},
                              reverse("withdrawals:demo", args=[demo.pk]), simulated=True))
    # PRD-03B: every sign-up method gets the same entry (email, mobile number or username).
    if user.email_verified:
        items.append(Activity(user.date_joined, "account", _("Account created and email confirmed")))
    else:
        items.append(Activity(user.date_joined, "account", _("Account created")))
    items = [item for item in items if item.when]
    items.sort(key=lambda item: item.when, reverse=True)
    return items[:limit]

