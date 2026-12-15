"""Remove old orphaned normalized images, never referenced or recent files."""
import re
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.advertising import creative_media
from apps.advertising.models import Advertisement


class Command(BaseCommand):
    help = "List orphaned advertisement images older than 24 hours; use --delete to remove them."

    def add_arguments(self, parser):
        parser.add_argument("--delete", action="store_true")

    def handle(self, *args, **options):
        store = creative_media.storage()
        if not store.exists(""):
            return
        cutoff = timezone.now() - timedelta(hours=24)
        _, filenames = store.listdir("")
        count = 0
        for key in filenames:
            if not re.fullmatch(r"[a-f0-9]{32}\.jpg", key):
                continue
            if store.get_modified_time(key) >= cutoff or Advertisement.objects.filter(image_key=key).exists():
                continue
            count += 1
            if options["delete"]:
                creative_media.delete_unreferenced(key)
        self.stdout.write(f"Old unreferenced advertisement images: {count}; deleted: {bool(options['delete'])}")
