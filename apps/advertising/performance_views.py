from urllib.parse import urlencode
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View
from apps.accounts.access import _deny_or_redirect
from apps.reports import services as reports
from . import performance, services, creatives
from .models import Organization, Advertisement, AdvertisementAnalyticsCoverage


class PerformanceView(View):
    staff_surface = True
    export = False

    def get(self, request, organization_id=None):
        denied = _deny_or_redirect(request, require_verified_email=True)
        if denied: return denied
        organization = membership = None
        if self.staff_surface:
            if not performance.can_view(request.user):
                reports.deny(request.user, "view", "advertising")
                raise PermissionDenied
            organizations = Organization.objects.all()
        else:
            try: organization = services.organization_for(request.user, organization_id)
            except services.NotFound: raise Http404 from None
            membership = services.membership_for(request.user, organization)
            organizations = Organization.objects.filter(pk=organization.pk)
        data = request.GET.copy()
        if not data.get("period"): data["period"] = "30"
        form = performance.FilterForm(data, organizations=organizations)
        valid = form.is_valid()
        report = coverage = availability = None
        export_url = reverse("administration:advertisement_performance_export") if self.staff_surface else reverse(
            "advertising:performance_export", args=[organization.pk])
        reset = reverse("administration:advertisement_performance") if self.staff_surface else reverse("advertising:performance", args=[organization.pk])
        if valid:
            period = form.report_period
            qs = performance.scope(organizations, form.cleaned_data)
            if self.export:
                if self.staff_surface and not reports.can_export(request.user, "advertising"):
                    reports.deny(request.user, "export", "advertising"); raise PermissionDenied
                if reports.EXPORTS_PER_HOUR.is_limited(request.user.pk):
                    return HttpResponse(_("You have exported many reports recently. Please wait a while."), status=429)
                reports.EXPORTS_PER_HOUR.hit(request.user.pk)
                scopes = [(_("Advertiser"), form.cleaned_data.get("advertiser") or organization or _("All")),
                          (_("Campaign"), form.cleaned_data.get("campaign") or _("All")),
                          (_("Advertisement"), form.cleaned_data.get("advertisement") or _("All")),
                          (_("Placement"), Advertisement.Placement(form.cleaned_data["placement"]).label if form.cleaned_data.get("placement") else _("All")),
                          (_("Advertisement type"), Advertisement.Type(form.cleaned_data["media_type"]).label if form.cleaned_data.get("media_type") else _("All"))]
                try: content = performance.export(request.user, qs, period, scope_labels=scopes)
                except reports.PeriodError as error:
                    form.add_error(None, str(error)); valid = False
                else:
                    response = HttpResponse(content, content_type="text/csv; charset=utf-8")
                    response["Content-Disposition"] = f'attachment; filename="clipcash-advertisements-{period.first}-{period.last}.csv"'
                    response["Cache-Control"] = "private, no-store"
                    response["X-Content-Type-Options"] = "nosniff"
                    return response
            if valid:
                report = performance.build(qs, period, exact=self.staff_surface, page=request.GET.get("page",1))
                coverage = AdvertisementAnalyticsCoverage.objects.filter(pk=1).first()
                item = form.cleaned_data.get("advertisement")
                if form.cleaned_data.get("media_type") == "PICTURE" or (item and item.media_type == "PICTURE" and not qs.filter(media_type="VIDEO").exists()):
                    video_labels = {performance.LABELS[key] for key in ("starts","completions","completion_rate","skips","skip_rate")}
                    report["cards"] = [(label, _("Not applicable") if label in video_labels else value) for label,value in report["cards"]]
                if item:
                    # One canonical live eligibility check for the scoped detail;
                    # aggregates never loop through every creative's media state.
                    from .creative_views import delivery_reason
                    availability = {"item": item, "reason": delivery_reason(item), "ready": creatives.media_ready(item)}
        from apps.administration.views import console_links
        params = request.GET.copy(); params.pop("page", None)
        from apps.core import features
        from apps.core.services import get_site_configuration
        context = {"layout": "administration/layout.html" if self.staff_surface else "advertising/layout.html",
            "nav": "advertisement_performance", "tab": "performance", "staff_surface": self.staff_surface,
            "organization": organization, "membership": membership,
            "is_owner": bool(membership and membership.role == membership.Role.OWNER),
            "can": console_links(request.user) if self.staff_surface else {}, "form": form,
            "report": report, "period": form.report_period if valid else None,
            "coverage": coverage, "availability": availability,
            "report_timezone": get_site_configuration().default_timezone,
            "delivery_enabled": features.is_enabled("advertisement_delivery"),
            "export_url": export_url + "?" + params.urlencode(), "reset_url": reset,
            "page_query": params.urlencode(), "can_export": not self.staff_surface or reports.can_export(request.user,"advertising"),
            "operational_url": reverse("administration:advertisements") + "?status=PUBLISHED" if self.staff_surface else reverse("advertising:advertisements")}
        context["can_manage_ads"] = not self.staff_surface or context["can"].get("campaigns", False)
        if valid:
            context["scope_campaign"] = form.cleaned_data.get("campaign")
            context["scope_organization"] = form.cleaned_data.get("advertiser") or organization
            if context["scope_campaign"]:
                context["advertisement_count"] = context["scope_campaign"].advertisements.count()
        response = render(request, "advertising/performance.html", context, status=200 if valid else 400)
        response["Cache-Control"] = "private, no-store"
        response["Referrer-Policy"] = "no-referrer"
        return response
