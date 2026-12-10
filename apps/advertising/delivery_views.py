"""Authenticated, CSRF-protected member delivery; previews use other endpoints."""
import json

from django.core.exceptions import ValidationError
from django.db import DatabaseError
from django.http import FileResponse, HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST
from apps.videos.models import Video
from apps.videos.providers import get_provider, ProviderError, ProviderNotConfigured
from apps.videos.media import stream_video
from apps.accounts.throttling import Throttle
from . import creative_media, delivery
from .models import Advertisement

DELIVERY_REQUESTS = Throttle("advertisement-delivery-request", limit=180, window_seconds=60)


def private(response):
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Referrer-Policy"] = "no-referrer"
    return response


def payload(row, request):
    if row is None:
        return None
    item = row.advertisement
    media_url = reverse("advertising:delivery_media", args=[row.pk])
    kind = "picture" if item.media_type == Advertisement.Type.PICTURE else "video"
    if item.video_id and item.video.provider != Video.Provider.LOCAL:
        playback = get_provider(item.video.provider).playback(item.video.provider_video_id,
            expires_in=max(1, int((row.expires_at - delivery.timezone.now()).total_seconds())), viewer=request.user)
        if playback.kind not in {"iframe", "video"}:
            raise delivery.Unavailable("provider_unavailable")
        media_url, kind = playback.url, playback.kind
    return {"id": str(row.pk), "authorization": delivery.token(row, request), "kind": kind,
        "media": media_url, "title": item.title, "description": item.description,
        "advertiser": item.organization.display_name, "destination": item.destination_url,
        "cta": item.cta_label, "seconds": item.display_seconds if kind == "picture" else item.video.duration_seconds,
        "skip": item.skip_after_seconds, "sequence": row.last_sequence, "state": row.state,
        "expires": row.expires_at.isoformat()}


@require_POST
def api(request):
    if not request.user.is_authenticated:
        return private(JsonResponse({"available": False}, status=403))
    # Count invalid/rolled-back attempts too. The lease's transactional counter
    # alone cannot retain a hit when validation rolls back its transaction.
    if DELIVERY_REQUESTS.is_limited(request.user.pk):
        response = private(JsonResponse({"available": False}, status=429))
        response["Retry-After"] = "60"
        return response
    DELIVERY_REQUESTS.hit(request.user.pk)
    try:
        if int(request.META.get("CONTENT_LENGTH") or 0) > 2048:
            raise ValueError()
        body = request.body
        if len(body) > 2048:
            raise ValueError()
        data = json.loads(body)
        if not isinstance(data, dict):
            raise ValueError()
        action = data.get("action")
        if action == "bootstrap":
            context = delivery.bootstrap(request, data.get("video"))
            result = {"context": delivery.token(context, request), "position": context.last_position_ms}
        elif action == "select":
            position = data.get("position", 0)
            if type(position) is not int or not 0 <= position <= 86_400_000:
                raise ValueError()
            row = delivery.select(request, data.get("context"), data.get("placement"), position=position,
                ended=data.get("ended") is True, previous=str(data.get("previous", ""))[:40])
            try:
                result = {"advertisement": payload(row, request)}
            except (ProviderError, ProviderNotConfigured):
                if row:
                    delivery.event(request, delivery.token(row, request), "failed", row.last_sequence + 1)
                raise
        elif action == "event":
            sequence, position = data.get("sequence"), data.get("position", 0)
            if type(sequence) is not int or type(position) is not int or not 0 <= position <= 360_000:
                raise ValueError()
            row = delivery.event(request, data.get("authorization"), data.get("event"), sequence, position,
                visible=data.get("visible") is True, media_ready=data.get("ready") is True,
                visible_fraction=data.get("visible_fraction", 0))
            result = {"state": row.state, "sequence": row.last_sequence}
        else:
            raise ValueError()
        return private(JsonResponse(result))
    except (delivery.Unavailable, ProviderError, ProviderNotConfigured):
        delivery.logger.info("Advertisement request unavailable")
        return private(JsonResponse({"available": False}, status=409))
    except (ValueError, TypeError, ValidationError, UnicodeDecodeError):
        return private(JsonResponse({"available": False}, status=400))
    except DatabaseError:
        # The transaction was rolled back: no state is acknowledged without its
        # durable event. Never log request bodies, tokens, media URLs or SQL.
        delivery.logger.error("Advertisement persistence unavailable")
        return private(JsonResponse({"available": False}, status=503))


@require_GET
def media(request, pk):
    if not request.user.is_authenticated:
        return private(HttpResponse(status=403))
    try:
        row = delivery.delivery_for(request, pk)
        item = row.advertisement
        if item.media_type == Advertisement.Type.PICTURE:
            response = FileResponse(creative_media.storage().open(item.image_key, "rb"), content_type="image/jpeg")
        elif item.video.provider == Video.Provider.LOCAL:
            response = stream_video(request, item.video)
        else:
            raise delivery.Unavailable("not_local_media")
        return private(response)
    except (delivery.Unavailable, OSError):
        delivery.logger.info("Advertisement media unavailable", extra={"delivery_id": str(pk)})
        return private(HttpResponse(status=404))
