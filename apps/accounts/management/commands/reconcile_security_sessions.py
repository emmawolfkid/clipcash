from django.core.management.base import BaseCommand, CommandError
from datetime import timedelta
from django.db.models import F, Q
from django.db import transaction
from django.contrib.sessions.models import Session
from django.utils import timezone
from apps.accounts.session_security import import_existing, Tracked


class Command(BaseCommand):
    help = "Discover up to 500 legacy Django sessions and close invalid monitoring references; preserve history."

    def add_arguments(self, parser): parser.add_argument("--limit", type=int, default=500)

    def handle(self, *args, **options):
        limit = options["limit"]
        if not 1 <= limit <= 5000: raise CommandError("limit must be between 1 and 5000")
        now = timezone.now()
        expired = list(Tracked.objects.filter(state="VALID").filter(
            Q(session__isnull=True) | Q(session__expire_date__lte=now) | Q(expires_at__lte=now)).values_list("pk", flat=True)[:limit])
        Tracked.objects.filter(pk__in=expired, state="VALID").filter(
            Q(session__isnull=True) | Q(session__expire_date__lte=now)).update(state="EXPIRED", closed_at=now)
        invalid = list(Tracked.objects.filter(state="VALID").filter(
            ~Q(credential_epoch=F("user__security_epoch")) | ~Q(user__status="ACTIVE")).values_list("pk", flat=True)[:limit])
        # An authenticated password-change request may still be rotating its
        # own key. Display eligibility is immediate; maintenance waits for a
        # five-minute quiet interval before finalizing the monitoring label.
        Tracked.objects.filter(pk__in=invalid, state="VALID").filter(
            ~Q(credential_epoch=F("user__security_epoch")) | ~Q(user__status="ACTIVE")).filter(
            Q(last_activity_at__lt=now-timedelta(minutes=5)) | Q(last_activity_at__isnull=True)).update(state="INVALIDATED", closed_at=now)
        keys=list(Session.objects.filter(expire_date__lte=now).order_by("expire_date","pk").values_list("pk",flat=True)[:limit])
        with transaction.atomic():
            locked=list(Tracked.objects.select_for_update().filter(session_id__in=keys).order_by("pk"))
            for row in locked:
                if row.state=="VALID" and Session.objects.filter(pk=row.session_id,expire_date__lte=now).exists():
                    Tracked.objects.filter(pk=row.pk,state="VALID").update(state="EXPIRED",closed_at=now)
            removed=Session.objects.filter(pk__in=keys,expire_date__lte=now).count()
            Session.objects.filter(pk__in=keys,expire_date__lte=now).delete()
        count = import_existing(limit)
        self.stdout.write(f"Discovered {count}; checked expiry {len(expired)}; checked invalidation {len(invalid)}; removed expired Django sessions {removed}. History retained.")
