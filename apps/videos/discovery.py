"""Explicitly approved public metadata. Never calls a playback or reward provider.

Initial scope: local, non-advertiser library videos. Approval covers the current
title, duration and local thumbnail. Editing metadata revokes approval. Bunny and
advertiser media require their own reviewed public-media boundary in a later phase.
"""
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from apps.audit.services import record_business_event
from apps.core import features

from .models import Video


def queryset():
    if not features.is_enabled("videos"):
        return Video.objects.none()
    return (Video.objects.select_related("category").filter(
        public_discovery=True, provider=Video.Provider.LOCAL, advertisement_only=False,
        publication_status=Video.Publication.PUBLISHED, processing_status=Video.Processing.READY,
        published_at__isnull=False,
    ).exclude(provider_video_id="").filter(Q(category__isnull=True) | Q(category__is_active=True))
        .exclude(advertiser_grants__isnull=False).exclude(campaigns__isnull=False)
        .exclude(advertisements__isnull=False)
        .order_by("-published_at", "pk"))


@dataclass(frozen=True)
class PublicCard:
    title: str
    duration: str
    thumbnail: str
    action_url: str
    action_label: object
    access_label: object


def cards(page, user):
    from apps.memberships.access import check_access

    result = []
    signed_in = bool(getattr(user, "is_authenticated", False))
    access = check_access(user) if signed_in else None
    from . import public_playback

    for video in page:
        publicly_playable = public_playback.can_play(video)
        if access and video.required_entitlement in (access.subscription.entitlements or []):
            url, label = reverse("videos:detail", args=[video.slug]), _("Watch video")
        elif publicly_playable:
            url, label = reverse("videos:detail", args=[video.slug]), _("Watch video")
        elif signed_in and features.is_enabled("memberships"):
            url, label = reverse("memberships:mine"), _("Review membership")
        elif signed_in:
            url, label = reverse("dashboard"), _("My account")
        elif features.is_enabled("registration"):
            url, label = reverse("accounts:register"), _("Register to watch")
        else:
            url, label = reverse("accounts:login"), _("Sign in to watch")
        result.append(PublicCard(video.title, video.duration_display,
                                 reverse("videos:public_thumbnail", args=[video.pk]) if video.thumbnail_file else "",
                                 url, label, _("Public video") if publicly_playable else _("Membership access")))
    return result


def set_approval(actor, video, *, approved):
    from . import services

    services._require(services.can_publish_videos, actor, "video.public_discovery", video)
    with transaction.atomic():
        video = Video.objects.select_for_update().get(pk=video.pk)
        if approved:
            # Approval is separate from member publication and excludes advertiser media.
            from apps.advertising.models import AdvertiserVideo, Campaign

            if (video.provider != Video.Provider.LOCAL or not video.is_playable or video.advertisement_only
                    or not video.provider_video_id or (video.category_id and not video.category.is_active)
                    or AdvertiserVideo.objects.filter(video=video).exists()
                    or Campaign.objects.filter(video=video).exists()
                    or video.advertisements.exists()):
                raise services.InvalidState(_("Only published local library videos can be approved for public discovery."))
        if video.public_discovery != approved:
            video.public_discovery = approved
            video.save(update_fields=["public_discovery", "updated_at"])
            record_business_event("video.public_discovery.changed", actor=actor, target=video,
                                  metadata={"approved": approved})
    return video


def approve(actor, video):
    return set_approval(actor, video, approved=True)


def hide(actor, video):
    return set_approval(actor, video, approved=False)
