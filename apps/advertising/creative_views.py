from datetime import timedelta

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import render, redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View

from apps.accounts.access import _deny_or_redirect
from apps.administration.views import console_links
from apps.audit.models import AuditEvent
from apps.core import features

from . import creatives, creative_media, services
from .creative_forms import AdvertisementForm, CampaignChoiceForm
from .models import Advertisement
from .views import form_errors


class AdvertisementView(View):
    page = "list"
    staff_surface = True

    def dispatch(self, request, *args, **kwargs):
        denied = _deny_or_redirect(request, require_verified_email=True)
        if denied:
            return denied
        if self.staff_surface:
            if not (services.can_manage_campaigns(request.user) or services.can_review_campaigns(request.user)):
                raise PermissionDenied
        elif services.advertiser_account_reason(request.user) != "ok":
            raise PermissionDenied
        if not self.staff_surface:
            from apps.core import features
            if not features.is_enabled("advertisers"):
                raise Http404
        try:
            return super().dispatch(request, *args, **kwargs)
        except services.NotFound:
            raise Http404 from None
        except services.NotAuthorized:
            raise PermissionDenied from None

    def url(self, name, **kwargs):
        return reverse(("administration:" if self.staff_surface else "advertising:") + name, kwargs=kwargs)

    def context(self, request, **kwargs):
        return {"layout": "administration/layout.html" if self.staff_surface else "advertising/layout.html",
                "can": console_links(request.user) if self.staff_surface else {}, "nav": "advertisements",
                "list_url": self.url("advertisements"), "create_url": self.url("advertisement_create"),
                "delivery_enabled": features.is_enabled("advertisement_delivery"),
                "staff_surface": self.staff_surface, "can_manage": services.can_manage_campaigns(request.user) or not self.staff_surface,
                "can_review": services.can_review_campaigns(request.user), **kwargs}

    def get(self, request, pk=None):
        if self.page == "list":
            qs = creatives.visible_to(request.user)
            query = request.GET.get("q", "").strip()
            if query:
                qs = qs.filter(Q(name__icontains=query) | Q(campaign__name__icontains=query) |
                               Q(campaign__organization__display_name__icontains=query))
            for key in ("status", "media_type"):
                if request.GET.get(key):
                    qs = qs.filter(**{key: request.GET[key]})
            from django.utils import timezone
            timing = request.GET.get("timing")
            if timing == "expired":
                qs = qs.filter(ends_at__lte=timezone.now())
            elif timing == "scheduled":
                qs = qs.filter(starts_at__gt=timezone.now())
            elif timing == "current":
                qs = qs.filter(starts_at__lte=timezone.now(), ends_at__gt=timezone.now())
            page = Paginator(qs, 25).get_page(request.GET.get("page"))
            for item in page:
                item.detail_url = self.url("advertisement", pk=item.pk)
                item.ready = creatives.media_ready(item)
                item.delivery_reason = delivery_reason(item)
            return render(request, "advertising/ads/list.html", self.context(request, page=page,
                statuses=Advertisement.Status.choices, types=Advertisement.Type.choices))
        if self.page == "media":
            item = creatives.get_for(request.user, pk)
            if not item.image_key:
                raise Http404
            try:
                response = FileResponse(creative_media.storage().open(item.image_key, "rb"), content_type="image/jpeg")
            except FileNotFoundError:
                raise Http404 from None
            response["Cache-Control"] = "private, no-store"
            response["X-Content-Type-Options"] = "nosniff"
            response["Content-Security-Policy"] = "default-src 'none'; sandbox"
            return response
        if self.page in ("create", "edit"):
            return self.form_page(request, pk)
        return self.detail(request, pk)

    def detail(self, request, pk, error=None):
        item = creatives.get_for(request.user, pk)
        history = list(AuditEvent.objects.filter(target_id=str(pk)).order_by("occurred_at"))
        labels = {"created": _("Created"), "updated": _("Updated"), "media_replaced": _("Media"),
                  "submit": _("Submit for review"), "approve": _("Approve"), "reject": _("Request changes"),
                  "publish": _("Publish"), "pause": _("Pause"), "resume": _("Resume"), "end": _("End advertisement"),
                  "archive": _("Archive"), "reopen": _("Change (needs new review)")}
        for event in history:
            event.label = labels.get(event.action.rsplit(".", 1)[-1], _("Updated"))
        context = self.context(request, item=item, error=error,
            delivery_reason=delivery_reason(item),
            edit_url=self.url("advertisement_edit", pk=pk), image_url=self.url("advertisement_media", pk=pk),
            preview=creatives.preview(request.user, item), ready=creatives.media_ready(item),
            preview_reason=services.preview_unavailable_reason(item.video) if item.video_id else "video_unavailable",
            blocker=creatives.publication_blocker(item),
            history=history,
            independent=request.user.pk not in (item.created_by_id, item.configured_by_id))
        response = render(request, "advertising/ads/detail.html", context)
        response["Cache-Control"] = "private, no-store"
        response["Referrer-Policy"] = "same-origin"
        return response

    def form_page(self, request, pk=None):
        item = creatives.get_for(request.user, pk) if pk else None
        if item:
            campaign = item.campaign
        else:
            choice = CampaignChoiceForm(request.POST or request.GET or None, user=request.user)
            if not choice.is_valid():
                return render(request, "advertising/ads/choose.html", self.context(request, form=choice))
            campaign = choice.cleaned_data["campaign"]
        services._require_editor(request.user, campaign.organization, "advertisement.configure")
        if item and not item.is_editable:
            return self.detail(request, pk, _("Reopen this advertisement before changing its configuration."))
        starts = campaign.starts_at
        if starts.second or starts.microsecond:
            starts = starts.replace(second=0, microsecond=0) + timedelta(minutes=1)
        initial = {"starts_at": starts, "ends_at": campaign.ends_at,
                   "media_type": "PICTURE", "placement": "BANNER"}
        if item:
            initial = {}
        form = AdvertisementForm(request.POST or None, request.FILES or None, campaign=campaign, instance=item, initial=initial)
        if request.method == "POST" and form.is_valid():
            try:
                revision = int(request.POST.get("revision", "0"))
                item = creatives.save(request.user, campaign, form.values(), item=item, expected_revision=revision,
                                      picture=form.cleaned_data.get("picture"))
                return redirect(self.url("advertisement", pk=item.pk))
            except (ValidationError, services.AdvertisingError) as exc:
                form_errors(form, exc)
            except ValueError:
                form.add_error(None, _("This advertisement changed. Reload it before continuing."))
        return render(request, "advertising/ads/form.html", self.context(request, form=form, item=item, campaign=campaign))

    def post(self, request, pk=None):
        if self.page in ("create", "edit"):
            return self.form_page(request, pk)
        if self.page != "detail":
            raise PermissionDenied
        item = creatives.get_for(request.user, pk)
        try:
            if request.POST.get("action") in ("end", "archive") and request.POST.get("confirm") != "yes":
                raise ValidationError(_("Confirm this permanent action."))
            creatives.transition(request.user, item, request.POST.get("action"),
                expected_revision=int(request.POST.get("revision", "0")), expected_status=request.POST.get("status"),
                reason=request.POST.get("reason", ""))
        except (ValidationError, services.AdvertisingError, ValueError) as exc:
            return self.detail(request, pk, "; ".join(getattr(exc, "messages", [str(exc)])))
        messages.success(request, _("Advertisement updated."))
        return redirect(self.url("advertisement", pk=pk))


def delivery_reason(item):
    decision = creatives.delivery_eligibility(item, placement=item.placement)
    return {
        "ok": _("Available to eligible members during ordinary videos."),
        "delivery_not_enabled": _("Automatic advertisement delivery is switched off."),
        "feature_disabled": _("Advertiser features are switched off."),
        "viewing_features_disabled": _("Video and membership features must be enabled."),
        "not_published": _("Only a published advertisement with current approval can be delivered."),
        "rotation_disabled": _("This advertisement is excluded from rotation."),
        "outside_schedule": _("Outside the advertisement or campaign schedule."),
        "campaign_not_active": _("The campaign is not active."),
        "configuration_unavailable": _("Advertiser, campaign, media or funding requirements are not satisfied."),
        "video_duration_unavailable": _("Video delivery requires a known duration of at most five minutes."),
    }.get(decision.reason, _("Currently unavailable for delivery."))
