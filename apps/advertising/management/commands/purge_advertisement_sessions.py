"""Bounded removal of expired coordination leases; no financial records touched."""
from datetime import timedelta
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from apps.advertising.models import AdvertisementSession


class Command(BaseCommand):
    help = "Remove a bounded batch of advertisement sessions expired at least 30 days ago."

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=500)

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 5000:
            raise CommandError("limit must be between 1 and 5000")
        ids = list(AdvertisementSession.objects.filter(expires_at__lt=timezone.now() - timedelta(days=30))
                   .order_by("expires_at").values_list("pk", flat=True)[:limit])
        AdvertisementSession.objects.filter(pk__in=ids).delete()
        self.stdout.write(f"Removed {len(ids)} expired advertisement sessions.")
