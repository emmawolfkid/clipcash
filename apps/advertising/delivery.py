"""ADS-02 leases. No viewing sessions, financial writes, or provider API uploads.

All mutations serialize on the member, then the browser session. Selection also
locks the placement mutex, parent campaign and creative (management lock order).
Client events coordinate presentation; they are not verified viewing evidence.
"""
from datetime import timedelta
import logging

from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from django.db.models import Count, Exists, F, OuterRef, Q, Subquery, Value
from django.db.models.functions import Coalesce
from django.dispatch import Signal
from django.utils import timezone
from django.utils.crypto import salted_hmac

from apps.core import features
from apps.videos import services as videos
from apps.videos.models import Video
from . import creatives
from .models import (Advertisement as Ad, AdvertisementSession as Session,
                     AdvertisementContext as Context, AdvertisementDelivery as Delivery,
                     AdvertisementRotation as Rotation, AdvertiserVideo, Campaign)

logger = logging.getLogger(__name__)
delivery_event = Signal()  # ADS-03: IDs, revision, placement, sequence, event only.
TERMINAL = {Delivery.State.COMPLETED, Delivery.State.SKIPPED, Delivery.State.FAILED}
SALT = "advertisement.delivery.v1"


class Unavailable(Exception):
    pass


def digest(request):
    if not request.user.is_authenticated or not request.session.session_key:
        raise Unavailable("authentication_required")
    return salted_hmac(SALT, request.session.session_key).hexdigest()


def token(obj, request):
    return signing.dumps({"id": str(obj.pk), "member": str(request.user.pk),
                          "browser": digest(request)}, salt=SALT, compress=True)


def token_id(value, request):
    try:
        data = signing.loads(value, salt=SALT, max_age=7200)
        if data["member"] != str(request.user.pk) or data["browser"] != digest(request):
            raise ValueError()
        return data["id"]
    except (signing.BadSignature, KeyError, ValueError, TypeError):
        raise Unavailable("invalid_authorization") from None


def emit(row, event):
    from .performance_events import record
    record(row, event)
    payload = {"delivery_id": str(row.pk), "advertisement_id": str(row.advertisement_id),
               "revision": row.revision, "placement": row.placement,
               "sequence": row.last_sequence, "event": event}
    transaction.on_commit(lambda: delivery_event.send_robust(sender=Delivery, **payload))


def enabled():
    # A fresh configuration read defeats the process-local 60-second flag cache
    # when an operator disables delivery. Financial switches remain untouched.
    from apps.core.models import SiteConfiguration
    config = SiteConfiguration.objects.filter(pk=1).first()
    return bool(config and features.is_enabled("advertisement_delivery", config)
                and features.is_enabled("advertisers", config)
                and features.is_enabled("videos", config) and features.is_enabled("memberships", config))


def lock_member(request):
    digest(request)
    if not enabled():
        raise Unavailable("delivery_not_enabled")
    get_user_model().objects.select_for_update().get(pk=request.user.pk)


def rate(session, now):
    if now - session.window_started_at >= timedelta(minutes=1):
        session.window_started_at, session.window_requests = now, 0
    if session.window_requests >= 120:
        raise Unavailable("rate_limited")
    session.window_requests += 1
    session.save(update_fields=["window_started_at", "window_requests"])


def access(context, request, now):
    if (context.session.member_id != request.user.pk or context.session.browser_digest != digest(request)
            or context.session.expires_at <= now
            or (context.video.category_id and not context.video.category.is_active)
            or videos.playback_decision(request.user, context.video)[0] != "ok"):
        raise Unavailable("context_unavailable")


@transaction.atomic
def bootstrap(request, video_id):
    lock_member(request)
    now = timezone.now()
    video = videos.library_queryset().select_related("category").filter(pk=video_id).first()
    if video is None or videos.playback_decision(request.user, video)[0] != "ok":
        raise Unavailable("original_unavailable")
    browser = digest(request)
    session = Session.objects.select_for_update().filter(member=request.user, browser_digest=browser,
                                                         expires_at__gt=now).order_by("-created_at").first()
    if session is None:
        if Session.objects.filter(member=request.user, created_at__gt=now - timedelta(hours=1)).count() >= 8:
            raise Unavailable("session_limit")
        session = Session.objects.create(member=request.user, browser_digest=browser,
                                         expires_at=now + timedelta(hours=2), window_started_at=now)
    rate(session, now)
    context = Context.objects.filter(session=session, video=video).first()
    if context is None:
        if session.contexts.count() >= 32:
            raise Unavailable("context_limit")
        context = Context.objects.create(session=session, video=video)
    return context


def context_for(request, authorization, now):
    pk = token_id(authorization, request)
    context = Context.objects.select_related("session", "video__category").filter(pk=pk).first()
    if context is None:
        raise Unavailable("context_unavailable")
    session = Session.objects.select_for_update().get(pk=context.session_id)
    context.session = session
    access(context, request, now)
    rate(session, now)
    return context


def valid(row, request, now, *, allow_terminal=False):
    if not enabled() or row.expires_at <= now or (row.state in TERMINAL and not allow_terminal):
        raise Unavailable("delivery_expired")
    access(row.context, request, now)
    item = row.advertisement
    if (row.revision != item.revision or not creatives.delivery_eligibility(
            item, placement=row.placement, member=request.user, original=row.context.video, now=now).eligible):
        raise Unavailable("delivery_ineligible")


def delivery_for(request, pk, *, now=None):
    row = Delivery.objects.select_related("context__session", "context__video__category",
        "advertisement__campaign__organization", "advertisement__video__category").filter(pk=pk).first()
    if row is None:
        raise Unavailable("delivery_unavailable")
    valid(row, request, now or timezone.now())
    return row


@transaction.atomic
def select(request, authorization, placement, *, position=0, ended=False, previous=""):
    lock_member(request)
    now = timezone.now()
    context = context_for(request, authorization, now)
    if placement not in Ad.Placement.values:
        raise Unavailable("invalid_placement")
    duration = context.video.duration_seconds or 0
    position = min(max(position, 0), duration * 1000)
    if context.original_started_at is None:
        context.original_started_at = now
    context.last_position_ms = max(context.last_position_ms, position)
    if ended and duration and position >= (duration - 1) * 1000:
        context.original_completed_at = now
    context.save(update_fields=["original_started_at", "original_completed_at", "last_position_ms"])
    if placement == Ad.Placement.MID_ROLL and (ended or context.original_completed_at or position >= (duration - 3) * 1000):
        return None
    if placement == Ad.Placement.POST_ROLL and (not context.original_completed_at or now - context.original_started_at < timedelta(seconds=2)):
        return None
    prior = context.deliveries.filter(placement=placement).order_by("-slot").first()
    slot = 0
    if prior:
        if placement != Ad.Placement.BANNER:
            try:
                return delivery_for(request, prior.pk, now=now)
            except Unavailable:
                return None  # A timed slot is never replayed after failure/completion/expiry.
        slot = prior.slot + 1
        if previous != str(prior.pk) or now < prior.created_at + timedelta(seconds=prior.advertisement.display_seconds):
            try:
                return delivery_for(request, prior.pk, now=now)
            except Unavailable:
                return None
    if Delivery.objects.filter(context__session=context.session).count() >= 120:
        return None
    Rotation.objects.get_or_create(placement=placement)
    Rotation.objects.select_for_update().get(placement=placement)
    frequency = Delivery.objects.filter(context__session=context.session, advertisement_id=OuterRef("pk")).order_by().values("advertisement").annotate(n=Count("pk")).values("n")
    candidates = Ad.objects.filter(status=Ad.Status.PUBLISHED, approved_revision=F("revision"),
        placement=placement, rotation_enabled=True, starts_at__lte=now, ends_at__gt=now,
        campaign__status=Campaign.Status.ACTIVE, campaign__starts_at__lte=now, campaign__ends_at__gt=now,
        campaign__approved_revision=F("campaign__revision"), campaign__organization__verification_status="APPROVED")
    from apps.memberships.access import check_access
    membership = check_access(request.user, entitlement=context.video.required_entitlement)
    if not membership:
        return None
    grant = AdvertiserVideo.objects.filter(organization_id=OuterRef("campaign__organization_id"),
                                            video_id=OuterRef("video_id"), revoked_at__isnull=True)
    candidates = candidates.annotate(has_grant=Exists(grant)).filter(
        Q(campaign__target_plans__isnull=True) | Q(campaign__target_plans=membership.subscription.plan_id)).filter(
        Q(media_type=Ad.Type.PICTURE) | Q(media_type=Ad.Type.VIDEO, has_grant=True,
            video__publication_status="PUBLISHED", video__processing_status="READY",
            video__duration_seconds__gte=1, video__duration_seconds__lte=300)).distinct()
    candidates = candidates.annotate(used=Coalesce(Subquery(frequency), Value(0))).filter(used__lt=F("frequency_limit"))
    if placement == Ad.Placement.MID_ROLL:
        candidates = candidates.filter(midroll_after_seconds__lte=position // 1000,
                                        midroll_after_seconds__lt=max(0, duration - 3))
    # Bounded metadata scan; no unbounded campaign loading. Stable global rotation.
    ids = list(candidates.order_by("priority", F("last_selected_at").asc(nulls_first=True), "pk").values_list("pk", "campaign_id")[:20])
    for pk, campaign_id in ids:
        candidate = Ad.objects.select_related("campaign__organization", "campaign__video__category", "video__category").get(pk=pk)
        if not creatives.delivery_eligibility(candidate, placement=placement, member=request.user, original=context.video, now=now).eligible:
            continue
        # Lock just one parent per request. Holding several unusable campaign
        # locks in placement-dependent order could otherwise deadlock rotation.
        campaign = Campaign.objects.select_for_update().select_related("organization", "video__category").get(pk=campaign_id)
        item = Ad.objects.select_for_update().select_related("video__category").get(pk=pk)
        item.campaign = campaign
        if not creatives.delivery_eligibility(item, placement=placement, member=request.user, original=context.video, now=now).eligible:
            return None
        seconds = item.display_seconds if item.media_type == Ad.Type.PICTURE else item.video.duration_seconds
        row = Delivery.objects.create(context=context, advertisement=item, revision=item.revision,
            placement=placement, slot=slot, expires_at=min(context.session.expires_at, now + timedelta(seconds=seconds + 60)))
        Ad.objects.filter(pk=item.pk).update(last_selected_at=now)
        emit(row, "selected")
        return row
    return None


@transaction.atomic
def event(request, authorization, event_name, sequence, position=0, *, visible=True, media_ready=True, visible_fraction=1):
    lock_member(request)
    now = timezone.now()
    pk = token_id(authorization, request)
    preliminary = Delivery.objects.filter(pk=pk).values("context__session_id").first()
    if preliminary is None:
        raise Unavailable("delivery_unavailable")
    session = Session.objects.select_for_update().get(pk=preliminary["context__session_id"])
    if session.member_id != request.user.pk or session.browser_digest != digest(request):
        raise Unavailable("delivery_unavailable")
    rate(session, now)
    row = Delivery.objects.select_for_update().get(pk=pk)
    if row.expires_at <= now or session.expires_at <= now:
        raise Unavailable("delivery_expired")
    access(row.context, request, now)
    # Replays acknowledge existing state but never emit duplicate signals.
    if sequence <= row.last_sequence:
        valid(row, request, now, allow_terminal=True)
        return row
    if event_name == "failed":
        # An authorized active lease can report broken media even when media
        # readiness has just changed. This grants no bytes or impressions.
        if row.state in TERMINAL or row.advertisement.revision != row.revision or row.advertisement.approved_revision != row.revision:
            raise Unavailable("delivery_ineligible")
    else:
        row = delivery_for(request, pk, now=now)
    if not 1 <= sequence <= 100 or sequence != row.last_sequence + 1:
        raise Unavailable("invalid_sequence")
    item = row.advertisement
    if event_name in {"presented", "started"} and not (
            visible is True and media_ready is True and type(visible_fraction) in (int, float)
            and 0.5 <= visible_fraction <= 1):
        raise Unavailable("presentation_unavailable")
    if event_name in {"presented", "started"} and getattr(row, event_name + "_at"):
        row.last_sequence = sequence
        row.save(update_fields=["last_sequence"])
        return row
    if event_name == "presented" and row.state == Delivery.State.SELECTED:
        row.state, row.presented_at = Delivery.State.PRESENTED, now
    elif event_name == "started" and item.media_type == Ad.Type.VIDEO and row.state == Delivery.State.PRESENTED:
        row.state, row.started_at = Delivery.State.STARTED, now
    elif event_name == "click" and row.presented_at and item.destination_url:
        if row.clicked_at:
            row.last_sequence = sequence
            row.save(update_fields=["last_sequence"])
            return row
        row.clicked_at = now
    elif event_name == "failed":
        row.state, row.finished_at = Delivery.State.FAILED, now
        logger.info("Advertisement playback failed", extra={"delivery_id": str(row.pk)})
    elif event_name in {"progress", "completed", "skipped"} and row.presented_at:
        if item.media_type == Ad.Type.VIDEO and event_name != "progress" and not row.started_at:
            raise Unavailable("start_required")
        elapsed = (now - (row.started_at or row.presented_at)).total_seconds()
        max_seconds = item.display_seconds if item.media_type == Ad.Type.PICTURE else item.video.duration_seconds
        # These bounded hints are never input to a financial decision. Reject an
        # instant completion/skip even if a client claims an arbitrary position.
        seconds = min(position / 1000, max_seconds, elapsed + 1)
        row.last_position_ms = max(row.last_position_ms, int(max(0, seconds) * 1000))
        if event_name == "skipped" and (item.media_type != Ad.Type.VIDEO or not item.skip_after_seconds
                                        or seconds < item.skip_after_seconds):
            raise Unavailable("skip_unavailable")
        if event_name == "completed" and seconds < max_seconds - 1:
            raise Unavailable("completion_unavailable")
        if event_name != "progress":
            row.state = Delivery.State.SKIPPED if event_name == "skipped" else Delivery.State.COMPLETED
            row.finished_at = now
    else:
        raise Unavailable("invalid_event")
    row.last_sequence = sequence
    row.save()
    emit(row, event_name)
    return row
