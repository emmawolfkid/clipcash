from django.http import HttpResponseRedirect
from django.templatetags.static import static
from django.views.decorators.http import require_safe
from django.views.generic import TemplateView

from apps.accounts.access import VerifiedAccountRequiredMixin
from apps.core import features

from .dashboard import member_activity, member_summary


@require_safe
def favicon(request):
    """FAV-01: /favicon.ico, which browsers and other clients request by convention (and for
    pages without icon links), answered with the collected, content-hashed ICO. A temporary
    redirect, cached for a day, because the hashed name changes when the icon does."""
    response = HttpResponseRedirect(static("images/favicon.ico"))
    response["Cache-Control"] = "public, max-age=86400"
    return response


class HomeView(TemplateView):
    """Public homepage. Read-only: links only, no forms beyond the site header.
    Registration links follow features.is_enabled("registration"), which the
    register view also enforces server-side. ``restricted_demo`` and
    ``financial_locked`` come from apps.core.context_processors.site."""

    template_name = "public/home.html"

    def get(self, request, *args, **kwargs):
        response = super().get(request, *args, **kwargs)
        response["Cache-Control"] = "private, no-store"
        return response

    def get_context_data(self, **kwargs):
        from django.core.paginator import Paginator
        from apps.videos import discovery

        context = super().get_context_data(**kwargs)
        page = Paginator(discovery.queryset(), 12).get_page(self.request.GET.get("page"))
        context.update(public_cards=discovery.cards(page, self.request.user), discovery_page=page)
        if self.request.user.is_authenticated:
            from apps.memberships.access import check_access
            context["public_membership_active"] = bool(check_access(self.request.user))
        return context


class MemberDashboardView(VerifiedAccountRequiredMixin, TemplateView):
    """Member home: read-only summary cards built from the domain services."""

    template_name = "members/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        summary = member_summary(self.request.user)
        recent_videos = []
        videos_locked = False
        if features.is_enabled("videos"):
            from apps.videos.services import catalogue_access, member_catalogue, thumbnail_url

            # PAY-LIVE-01B: the same rule as the video library; no titles or signed
            # thumbnails for members without a current membership.
            access = catalogue_access(self.request.user)
            videos_locked = not access
            if access:
                recent_videos = list(member_catalogue(access.subscription).order_by("-published_at")[:4])
                for video in recent_videos:
                    video.thumbnail = thumbnail_url(video)
        # UI-04 presentation only: public plan catalogue and supported destination labels.
        # Bounded, read-only; plan details retain all purchase/eligibility decisions.
        from apps.memberships.models import MembershipPlan
        from apps.withdrawals.models import PayoutBeneficiary
        dashboard_plans = (list(MembershipPlan.objects.filter(
            status=MembershipPlan.Status.ACTIVE, is_public=True)[:4])
            if features.is_enabled("memberships") else [])
        from apps.accounts.services import email_change_available

        # UI-DASH-02: up to three sponsored videos the member can watch now, from the same delivery
        # query as the Sponsored videos page (approval, schedule, targeting and plan checks included).
        sponsored_offers = []
        if features.is_enabled("advertisers"):
            from apps.viewing import services as viewing

            sponsored_offers = viewing.with_thumbnails(
                [offer for offer in viewing.campaign_offers(self.request.user) if not offer["locked"]][:3])

        context.update({"nav": "dashboard", "summary": summary, "recent_videos": recent_videos,
                        "videos_locked": videos_locked, "dashboard_plans": dashboard_plans,
                        "sponsored_offers": sponsored_offers,
                        "dashboard_networks": [*PayoutBeneficiary.Network.choices,
                                               (PayoutBeneficiary.Kind.BANK, PayoutBeneficiary.Kind.BANK.label)],
                        # REG-04: the unconfirmed-email reminder offers a way to correct the address.
                        "email_change_available": email_change_available(self.request.user),
                        # Kept for templates and tests that read them directly.
                        "membership": summary.membership.get("subscription"),
                        "pending": summary.membership.get("pending")})
        return context


class MemberActivityView(VerifiedAccountRequiredMixin, TemplateView):
    """The member's own recent activity (safe summaries, newest first, bounded)."""

    template_name = "members/activity.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update({"nav": "activity", "activity": member_activity(self.request.user),
                        "breadcrumbs": [("Dashboard", "dashboard")]})
        return context


class MemberTransactionsView(VerifiedAccountRequiredMixin, TemplateView):
    """One member destination, with each financial record type kept distinct."""
    template_name = "members/transactions.html"

    def get_context_data(self, **kwargs):
        from apps.memberships.models import Subscription
        from apps.payments.models import ManualMembershipPayment
        from apps.viewing import services as viewing
        from apps.wallets import wallet_services
        from apps.wallets.models import Wallet
        from apps.withdrawals.models import WithdrawalRequest

        user = self.request.user
        wallet = Wallet.objects.filter(member=user).first()
        context = super().get_context_data(**kwargs)
        manual = (ManualMembershipPayment.objects.filter(member=user).order_by("-created_at")[:20])
        context.update({
            "nav": "transactions",
            "wallet_transactions": wallet_services.history(wallet)[:30] if wallet else [],
            "payments": manual,
            "subscriptions": Subscription.objects.filter(member=user).order_by("-updated_at")[:15],
            "withdrawals": WithdrawalRequest.objects.filter(member=user).order_by("-created_at")[:20],
            "viewing_history": viewing.member_history(user)[:20],
        })
        return context
