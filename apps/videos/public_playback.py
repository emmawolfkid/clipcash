"""Separate, explicit authorization for anonymous full-video playback."""
from django.db import transaction
from django.db.models import Q
from django.utils.translation import gettext_lazy as _

from apps.audit.services import record_business_event
from apps.core import features

from .models import Video
from .providers.local import ID_PATTERN


def _base_eligible(video):
    if (not features.is_enabled("videos") or video.provider != Video.Provider.LOCAL or video.is_demo
            or video.advertisement_only or video.publication_status != Video.Publication.PUBLISHED
            or video.processing_status != Video.Processing.READY or video.published_at is None
            or not ID_PATTERN.fullmatch(str(video.provider_video_id or ""))):
        return False
    if video.category_id and not video.category.is_active:
        return False
    from apps.advertising.models import AdvertiserVideo, Campaign

    return not (AdvertiserVideo.objects.filter(video=video).exists()
                or Campaign.objects.filter(video=video).exists()
                or video.advertisements.exists())


def can_play(video):
    """Read the current record and relational authorization state; callers recheck per request."""
    return bool(video and video.public_playback and _base_eligible(video))


def queryset():
    if not features.is_enabled("videos"):
        return Video.objects.none()
    return (Video.objects.filter(public_playback=True, provider=Video.Provider.LOCAL,
                                 advertisement_only=False, publication_status=Video.Publication.PUBLISHED,
                                 processing_status=Video.Processing.READY, published_at__isnull=False)
            .exclude(provider_video_id="").filter(Q(category__isnull=True) | Q(category__is_active=True))
            .exclude(advertiser_grants__isnull=False).exclude(campaigns__isnull=False)
            .exclude(advertisements__isnull=False))


def set_approval(actor, video, *, approved):
    from . import services

    services._require(services.can_publish_videos, actor, "video.public_playback", video)
    with transaction.atomic():
        video = Video.objects.select_for_update().select_related("category").get(pk=video.pk)
        if approved and not _base_eligible(video):
            raise services.InvalidState(_("Only published, ready local library videos without advertiser content can be made public."))
        if video.public_playback != approved:
            video.public_playback = approved
            video.save(update_fields=["public_playback", "updated_at"])
            record_business_event("video.public_playback.changed", actor=actor, target=video,
                                  metadata={"approved": approved})
    return video


def approve(actor, video):
    return set_approval(actor, video, approved=True)


def revoke(actor, video):
    return set_approval(actor, video, approved=False)
