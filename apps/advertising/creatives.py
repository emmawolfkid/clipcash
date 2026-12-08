"""Reviewed creative management and shared configuration eligibility. No accounting."""
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.audit.services import record_business_event
from apps.core import features
from apps.videos.models import Video
from apps.videos.providers import get_provider, ProviderError, ProviderNotConfigured
from django.conf import settings

from . import services, creative_media
from .models import Advertisement, Campaign

S = Advertisement.Status
FIELDS = ("name", "title", "description", "media_type", "video", "placement", "starts_at", "ends_at",
          "destination_url", "cta_label", "display_seconds", "priority", "rotation_enabled",
          "frequency_limit", "skip_after_seconds", "midroll_after_seconds")


def visible_to(user):
    qs = Advertisement.objects.select_related("campaign__organization", "video__category", "created_by", "reviewed_by")
    if services.can_manage_campaigns(user) or services.can_review_campaigns(user):
        return qs
    return qs.filter(campaign__organization__in=services.organizations_for(user))


def get_for(user, pk):
    item = visible_to(user).filter(pk=pk).first()
    if item is None:
        raise services.NotFound(_("Advertisement not found."))
    return item


def validate(item):
    errors = {}
    for field in ("name", "title"):
        setattr(item, field, getattr(item, field).strip())
    campaign = item.campaign
    for field in ("starts_at", "ends_at"):
        value = getattr(item, field)
        if value is None or timezone.is_naive(value):
            errors[field] = _("Enter a date and time with a timezone.")
    if not errors:
        if item.starts_at < campaign.starts_at or item.ends_at > campaign.ends_at or item.ends_at <= item.starts_at:
            errors["ends_at"] = _("Advertisement dates must be inside the campaign schedule, with the end after the start.")
    if item.destination_url:
        try:
            URLValidator(schemes=["https", "http"])(item.destination_url)
            parsed = urlsplit(item.destination_url)
            if parsed.username or parsed.password or any(ord(c) < 33 for c in item.destination_url):
                raise ValueError()
        except (ValidationError, ValueError):
            errors["destination_url"] = _("Enter an HTTP or HTTPS destination without embedded credentials.")
    if bool(item.destination_url) != bool(item.cta_label):
        errors["cta_label"] = _("Provide both a destination URL and a call-to-action label, or leave both empty.")
    if item.media_type == Advertisement.Type.PICTURE:
        if item.video_id or item.skip_after_seconds is not None:
            errors["video"] = _("Picture advertisements cannot use video or skip settings.")
    elif item.media_type == Advertisement.Type.VIDEO:
        if item.placement == Advertisement.Placement.BANNER:
            errors["placement"] = _("Sponsored banners require picture media.")
        if item.image_key:
            errors["media_type"] = _("Replace the media when changing advertisement type.")
        if item.video_id and not services.video_authorized(item.organization, item.video):
            errors["video"] = _("Choose a video your advertiser account is authorized to use.")
        if item.skip_after_seconds is not None and not 5 <= item.skip_after_seconds <= 60:
            errors["skip_after_seconds"] = _("Skip time must be between 5 and 60 seconds.")
        if item.video_id and item.skip_after_seconds and item.video.duration_seconds and item.skip_after_seconds >= item.video.duration_seconds:
            errors["skip_after_seconds"] = _("Skip time must be shorter than the video.")
    if item.placement == Advertisement.Placement.MID_ROLL:
        if item.midroll_after_seconds is None or not 30 <= item.midroll_after_seconds <= 7200:
            errors["midroll_after_seconds"] = _("Mid-roll timing must be between 30 and 7200 seconds.")
    elif item.midroll_after_seconds is not None:
        errors["midroll_after_seconds"] = _("Mid-roll timing applies only during member video.")
    if errors:
        raise ValidationError(errors)
    item.full_clean()


def media_ready(item):
    if item.media_type == Advertisement.Type.PICTURE:
        return bool(item.image_key and creative_media.storage().exists(item.image_key))
    video = item.video
    return bool(video and services.video_authorized(item.organization, video)
                and services.video_available(video)
                and (video.provider != Video.Provider.BUNNY or video.last_synced_at))


def publication_blocker(item):
    campaign = item.campaign
    if not item.organization.is_approved:
        return _("Advertiser approval is required.")
    if campaign.status not in (Campaign.Status.ACTIVE, Campaign.Status.SCHEDULED):
        return _("The campaign must be approved and active or scheduled.")
    if campaign.approved_revision != campaign.revision:
        return _("Campaign approval is out of date.")
    if campaign.kind == Campaign.Kind.VIDEO_VIEW and services._activation_blocker(campaign, timezone.now()):
        return _("The campaign's video must remain authorized, approved and ready.")
    if item.ends_at <= timezone.now():
        return _("The advertisement has ended.")
    try:
        validate(item)
    except ValidationError:
        return _("Advertisement dates must be inside the campaign schedule, with the end after the start.")
    if not media_ready(item):
        return _("Approved, ready media is required.")
    # Ordinary promotional configuration never promises a reward. Where a real
    # reward policy is enabled, preserve the existing campaign financial gate.
    if campaign.kind != Campaign.Kind.PROMOTIONAL and features.is_enabled("real_money_rewards") and not campaign.financially_eligible:
        return _("Verified campaign funding is required.")
    return ""


def _event(action, actor, item, old_status):
    record_business_event("advertisement." + action, actor=actor, target=item,
                          metadata={"from_status": old_status, "revision": item.revision})


def save(actor, campaign, values, *, item=None, expected_revision=None, picture=None):
    services._require_editor(actor, campaign.organization, "advertisement.configure")
    data = creative_media.normalize_image(picture) if picture is not None else None
    new_key = ""
    try:
        with transaction.atomic():
            campaign = Campaign.objects.select_for_update().get(pk=campaign.pk)
            services._require_editor(actor, campaign.organization, "advertisement.configure")
            if campaign.status in ("COMPLETED", "CANCELLED", "ARCHIVED") or not campaign.organization.is_approved:
                raise services.InvalidState(_("Choose an approved advertiser and an unfinished campaign."))
            creating = item is None
            if creating:
                item = Advertisement(campaign=campaign, created_by=actor, configured_by=actor)
            else:
                item = Advertisement.objects.select_for_update().get(pk=item.pk, campaign=campaign)
                if not item.is_editable or item.revision != expected_revision:
                    raise services.StaleDecision(_("This advertisement changed. Reload it before continuing."))
            old_status, old_key = item.status, item.image_key
            for name in FIELDS:
                if name in values:
                    setattr(item, name, values[name])
            if item.media_type == Advertisement.Type.VIDEO:
                item.image_key = ""
            else:
                item.video = None
            if data is not None:
                if item.media_type != Advertisement.Type.PICTURE:
                    raise ValidationError(_("Choose picture advertisement type before uploading a picture."))
                new_key = creative_media.save_image(data)
                item.image_key = new_key
            item.status = S.DRAFT
            item.configured_by = actor
            if not creating:
                item.revision += 1
            item.approved_revision = None
            item.reviewed_by = None
            item.reviewed_at = None
            validate(item)
            item.save()
            _event("created" if creating else "updated", actor, item, old_status)
            if old_key != item.image_key:
                _event("media_replaced", actor, item, old_status)
                transaction.on_commit(lambda: creative_media.delete_unreferenced(old_key))
        return item
    except Exception:
        if new_key:
            creative_media.delete_unreferenced(new_key)
        raise


def transition(actor, item, action, *, expected_revision, expected_status, reason=""):
    # Permission denials are recorded before entering the transaction.
    reviewer = action in ("approve", "reject", "publish", "resume") or (
        action in ("pause", "end", "archive") and services.can_review_campaigns(actor))
    if reviewer:
        services._require_staff(services.can_review_campaigns, actor, "advertisement." + action, item)
    else:
        services._require_editor(actor, item.organization, "advertisement." + action)
    with transaction.atomic():
        # Consistent lock order: campaign, then its creative. Parent eligibility
        # cannot change halfway through a publication decision.
        campaign = Campaign.objects.select_for_update().select_related("organization").get(pk=item.campaign_id)
        item = Advertisement.objects.select_for_update().get(pk=item.pk)
        item.campaign = campaign
        if not reviewer:
            services._require_editor(actor, campaign.organization, "advertisement." + action)
        if item.revision != expected_revision or item.status != expected_status:
            raise services.StaleDecision(_("This advertisement changed. Reload it before continuing."))
        old_status = item.status
        destinations = {
            "submit": ({S.DRAFT}, S.SUBMITTED), "approve": ({S.SUBMITTED}, S.APPROVED),
            "reject": ({S.SUBMITTED}, S.REJECTED), "publish": ({S.APPROVED}, S.PUBLISHED),
            "pause": ({S.PUBLISHED}, S.PAUSED), "resume": ({S.PAUSED}, S.PUBLISHED),
            "end": ({S.DRAFT, S.REJECTED, S.SUBMITTED, S.APPROVED, S.PUBLISHED, S.PAUSED}, S.ENDED),
            "archive": ({S.ENDED, S.REJECTED}, S.ARCHIVED),
            "reopen": ({S.SUBMITTED, S.APPROVED, S.PAUSED}, S.DRAFT),
        }
        if action not in destinations or item.status not in destinations[action][0]:
            raise services.InvalidState(_("This action is not available in the current state."))
        if action in ("approve", "reject"):
            if actor.pk in (item.created_by_id, item.configured_by_id) or services.membership_for(actor, item.organization):
                raise services.NotAuthorized(_("A different reviewer must review this advertisement."))
            item.review_notes = services._reason(reason, required=action == "reject")
            if action == "approve":
                blocker = publication_blocker(item)
                if blocker:
                    raise services.InvalidState(blocker)
                item.approved_revision = item.revision
            item.reviewed_by = actor
            item.reviewed_at = timezone.now()
        if action in ("submit", "publish", "resume"):
            blocker = publication_blocker(item)
            if blocker:
                raise services.InvalidState(blocker)
        if action in ("publish", "resume") and item.approved_revision != item.revision:
            raise services.InvalidState(_("Advertisement approval is required."))
        item.status = destinations[action][1]
        if action == "reopen":
            item.revision += 1
            item.approved_revision = None
            item.reviewed_by = None
            item.reviewed_at = None
        item.full_clean()
        item.save()
        _event(action, actor, item, old_status)
        return item


@dataclass(frozen=True)
class DeliveryDecision:
    eligible: bool
    reason: str


def delivery_eligibility(item, *, placement, now=None, member=None, original=None):
    """Configuration gate, plus current member/original access when supplied.

    Frequency and idempotency are enforced under session locks by delivery.select.
    A configuration-only decision is suitable for management, not a media grant.
    """
    now = now or timezone.now()
    if not features.is_enabled("advertisers"):
        return DeliveryDecision(False, "feature_disabled")
    if item.status != S.PUBLISHED or item.approved_revision != item.revision:
        return DeliveryDecision(False, "not_published")
    if item.placement != placement:
        return DeliveryDecision(False, "placement_mismatch")
    if not item.rotation_enabled:
        return DeliveryDecision(False, "rotation_disabled")
    if not (item.starts_at <= now < item.ends_at and item.campaign.starts_at <= now < item.campaign.ends_at):
        return DeliveryDecision(False, "outside_schedule")
    if item.campaign.status != Campaign.Status.ACTIVE:
        return DeliveryDecision(False, "campaign_not_active")
    if publication_blocker(item):
        return DeliveryDecision(False, "configuration_unavailable")
    if not features.is_enabled("advertisement_delivery"):
        return DeliveryDecision(False, "delivery_not_enabled")
    if not features.is_enabled("videos") or not features.is_enabled("memberships"):
        return DeliveryDecision(False, "viewing_features_disabled")
    if member is not None:
        from apps.videos.services import playback_decision
        if original is None or playback_decision(member, original)[0] != "ok":
            return DeliveryDecision(False, "original_unavailable")
        from apps.memberships.access import check_access
        access = check_access(member, entitlement=original.required_entitlement)
        if not access:
            return DeliveryDecision(False, access.reason)
        plans = item.campaign.target_plans
        if plans.exists() and not plans.filter(pk=access.subscription.plan_id).exists():
            return DeliveryDecision(False, "plan_not_targeted")
        if item.campaign.kind == Campaign.Kind.VIDEO_VIEW and not services.campaign_eligibility(item.campaign, member, now):
            return DeliveryDecision(False, "campaign_member_ineligible")
    if item.media_type == Advertisement.Type.VIDEO and (not item.video.duration_seconds or item.video.duration_seconds > 300):
        return DeliveryDecision(False, "video_duration_unavailable")
    return DeliveryDecision(True, "ok")


def preview(actor, item):
    item = get_for(actor, item.pk)
    if item.media_type != Advertisement.Type.VIDEO or not media_ready(item):
        return None
    try:
        return get_provider(item.video.provider).playback(item.video.provider_video_id,
            expires_in=settings.VIDEO_PLAYBACK_TOKEN_SECONDS, viewer=actor)
    except (ProviderError, ProviderNotConfigured):
        return None
