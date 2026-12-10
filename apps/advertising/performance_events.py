"""Synchronous, bounded durable event source and transactional projection.

No worker or signal is needed for correctness. A persistence error rolls back
the delivery transition. The API refuses it; the bounded player recovers to the
original. Reporting can be rebuilt from these source events after lease purge.
"""
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from .models import AdvertisementPerformance as Performance, AdvertisementPerformanceEvent as Event

TIMESTAMPS = {"selected": "selected_at", "presented": "presented_at", "started": "started_at",
              "completed": "completed_at", "skipped": "skipped_at", "click": "clicked_at", "failed": "failed_at"}


def record(row, kind):
    if kind not in TIMESTAMPS:
        return  # Progress is coordination only; never an unbounded event stream.
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError("Analytics must share the delivery transaction")
    now = timezone.now()
    if kind == "selected":
        item = row.advertisement
        fact = Performance.objects.create(id=row.pk, advertisement_id=item.pk, revision=row.revision,
            campaign_id=item.campaign_id, organization_id=item.organization.pk,
            advertisement_name=item.name, campaign_name=item.campaign.name,
            organization_name=item.organization.display_name, placement=row.placement, media_type=item.media_type,
            audience_key=salted_hmac("advertisement.analytics.audience.v1", str(row.context.session.member_id), algorithm="sha256").hexdigest(),
            selected_at=now)
    else:
        fact = Performance.objects.select_for_update().filter(pk=row.pk).first()
        if fact is None:
            # A pre-coverage lease has no durable selection snapshot. It cannot
            # honestly be backfilled from its current (possibly edited) creative.
            from .delivery import Unavailable
            raise Unavailable("legacy_delivery")
    if Event.objects.filter(performance=fact, kind=kind).exists():
        return
    Event.objects.create(performance=fact, kind=kind, sequence=row.last_sequence, occurred_at=now)
    if kind != "selected":
        field = TIMESTAMPS[kind]
        setattr(fact, field, now)
        fact.save(update_fields=[field])


@transaction.atomic
def reconcile(performance_id):
    """One bounded lease projection, at most seven source events. Idempotent."""
    fact = Performance.objects.select_for_update().get(pk=performance_id)
    events = dict(fact.events.values_list("kind", "occurred_at"))
    if "selected" not in events:
        raise ValueError("Missing durable selection event")
    for kind, field in TIMESTAMPS.items():
        setattr(fact, field, events.get(kind))
    fact.save(update_fields=list(TIMESTAMPS.values()))
    return fact
