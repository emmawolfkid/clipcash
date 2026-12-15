"""Recover bounded transactional projections from durable source events."""
from django.core.management.base import BaseCommand, CommandError
from apps.advertising.models import AdvertisementPerformance
from apps.advertising.performance_events import reconcile


class Command(BaseCommand):
    help = "Rebuild a bounded analytics projection batch; no source events are deleted."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=500)
        parser.add_argument("--after", default="")

    def handle(self, *args, **options):
        if not 1 <= options["limit"] <= 5000:
            raise CommandError("limit must be between 1 and 5000")
        rows = AdvertisementPerformance.objects.order_by("pk")
        if options["after"]:
            from uuid import UUID
            try: cursor = UUID(options["after"])
            except ValueError: raise CommandError("after must be a UUID") from None
            rows = rows.filter(pk__gt=cursor)
        ids = list(rows.values_list("pk", flat=True)[:options["limit"]])
        for identity in ids: reconcile(identity)
        self.stdout.write(f"Reconciled {len(ids)} deliveries; next cursor: {ids[-1] if ids else '-'}")
