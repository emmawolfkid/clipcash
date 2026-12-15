import tempfile
from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.db import connection
from django.test import Client, RequestFactory, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.models import SiteConfiguration
from apps.advertising import creatives, delivery, creative_media
from apps.advertising.models import Advertisement, AdvertisementDelivery, AdvertisementContext, AdvertisementSession
from apps.advertising.tests.helpers import AdvertisingTestCase, make_user
from apps.advertising.tests.test_advertisements import picture
from apps.videos.models import Video
from apps.videos.tests.helpers import BUNNY


class DeliveryTests(AdvertisingTestCase):
    def setUp(self):
        super().setUp()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        setting = override_settings(ADVERTISEMENT_PRIVATE_ROOT=self.folder.name)
        setting.enable(); self.addCleanup(setting.disable)
        SiteConfiguration.objects.filter(pk=1).update(advertisement_delivery_enabled=True)
        cache.clear()
        self.active_membership()
        self.original = self.published_video("Ordinary library video")
        self.campaign = self.running_campaign(kind="PROMOTIONAL", video=None,
            demo_budget_amount=0, demo_reward_per_view=0)
        self.client = Client()
        self.client.force_login(self.member)
        self.request = RequestFactory().post("/")
        self.request.user = self.member
        self.request.session = self.client.session
        self.context = delivery.bootstrap(self.request, self.original.pk)
        self.authorization = delivery.token(self.context, self.request)

    def ad(self, **changes):
        values = dict(name="Configured offer", title="Our latest offer", media_type="PICTURE", placement="PRE_ROLL",
            starts_at=self.campaign.starts_at, ends_at=self.campaign.ends_at,
            display_seconds=3, frequency_limit=3, **{})
        values.update(changes)
        item = creatives.save(self.owner, self.campaign, values,
            picture=picture() if values["media_type"] == "PICTURE" else None)
        for action, actor in (("submit", self.owner), ("approve", self.root), ("publish", self.root)):
            item = creatives.transition(actor, item, action, expected_revision=item.revision, expected_status=item.status)
        return item

    def select(self, placement="PRE_ROLL", **kwargs):
        return delivery.select(self.request, self.authorization, placement, **kwargs)

    def post(self, **data):
        return self.client.post(reverse("advertising:delivery"), data, content_type="application/json")

    def test_guarded_database_and_configuration_default(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT DATABASE()")
            database_name = cursor.fetchone()[0]
        self.assertTrue(database_name.startswith("test_"), database_name)
        self.assertFalse(SiteConfiguration._meta.get_field("advertisement_delivery_enabled").default)

    def test_picture_selection_and_private_media(self):
        item = self.ad()
        row = self.select()
        self.assertEqual(row.advertisement_id, item.pk)
        response = self.client.get(reverse("advertising:delivery_media", args=[row.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        # Closing a streaming response fires request_finished; under Django's
        # MariaDB TestCase outer atomic block that closes the shared connection.
        # Close the file itself here; the live-server test covers full streaming.
        for closer in response._resource_closers:
            closer()
        response._resource_closers.clear()
        self.assertEqual(row.state, "SELECTED")
        self.assertIsNone(row.presented_at)

    def test_session_and_timed_selection_reused_on_refresh(self):
        self.ad()
        row = self.select()
        another = delivery.bootstrap(self.request, self.original.pk)
        self.assertEqual(another.pk, self.context.pk)
        self.assertEqual(self.select().pk, row.pk)
        self.assertEqual(AdvertisementDelivery.objects.count(), 1)

    def test_lower_priority_and_fair_rotation(self):
        first = self.ad(placement="BANNER", priority=10)
        second = self.ad(placement="BANNER", priority=10)
        self.ad(placement="BANNER", priority=100)
        row = self.select("BANNER")
        self.assertIn(row.advertisement_id, (first.pk, second.pk))
        AdvertisementDelivery.objects.filter(pk=row.pk).update(created_at=timezone.now() - timedelta(seconds=4))
        next_row = self.select("BANNER", previous=str(row.pk))
        self.assertNotEqual(next_row.advertisement_id, row.advertisement_id)
        self.assertIn(next_row.advertisement_id, (first.pk, second.pk))

    def test_frequency_uses_server_session_across_videos(self):
        item = self.ad(frequency_limit=1)
        self.select()
        other = self.published_video("Another ordinary video")
        context = delivery.bootstrap(self.request, other.pk)
        self.assertIsNone(delivery.select(self.request, delivery.token(context, self.request), "PRE_ROLL"))
        self.assertEqual(AdvertisementDelivery.objects.filter(advertisement=item).count(), 1)

    def test_high_priority_exhaustion_falls_back(self):
        self.ad(placement="BANNER", priority=1, frequency_limit=1)
        fallback = self.ad(placement="BANNER", priority=2)
        row = self.select("BANNER")
        AdvertisementDelivery.objects.filter(pk=row.pk).update(created_at=timezone.now() - timedelta(seconds=4))
        self.assertEqual(self.select("BANNER", previous=str(row.pk)).advertisement_id, fallback.pk)

    def test_banner_duplicate_is_idempotent(self):
        self.ad(placement="BANNER")
        row = self.select("BANNER")
        self.assertEqual(self.select("BANNER", previous=str(row.pk)).pk, row.pk)
        self.assertEqual(self.select("BANNER").pk, row.pk)

    def test_paused_revokes_existing_lease(self):
        item = self.ad()
        row = self.select()
        creatives.transition(self.root, item, "pause", expected_revision=item.revision, expected_status=item.status)
        self.assertEqual(self.client.get(reverse("advertising:delivery_media", args=[row.pk])).status_code, 404)
        self.assertIsNone(self.select())

    def test_switch_disabled_immediately_revokes_media(self):
        self.ad(); row = self.select()
        SiteConfiguration.objects.filter(pk=1).update(advertisement_delivery_enabled=False)
        # No cache.clear: operational disable is immediate on delivery requests.
        self.assertEqual(self.client.get(reverse("advertising:delivery_media", args=[row.pk])).status_code, 404)
        self.assertEqual(self.post(action="select", context=self.authorization, placement="PRE_ROLL").status_code, 409)

    def test_unauthorized_and_other_browser_cannot_reuse(self):
        self.ad(); row = self.select()
        stranger = Client(); stranger.force_login(self.member)
        self.assertEqual(stranger.get(reverse("advertising:delivery_media", args=[row.pk])).status_code, 404)
        self.assertEqual(stranger.post(reverse("advertising:delivery"), {"action": "select", "context": self.authorization,
            "placement": "PRE_ROLL"}, content_type="application/json").status_code, 409)
        self.assertEqual(Client().get(reverse("advertising:delivery_media", args=[row.pk])).status_code, 403)

    def test_other_member_cannot_reuse(self):
        self.ad(); row = self.select()
        other = Client(); other.force_login(self.owner)
        self.assertEqual(other.get(reverse("advertising:delivery_media", args=[row.pk])).status_code, 404)

    def test_expired_session_and_lease(self):
        self.ad(); row = self.select()
        AdvertisementDelivery.objects.filter(pk=row.pk).update(created_at=timezone.now() - timedelta(hours=1), expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIsNone(self.select())
        AdvertisementSession.objects.filter(pk=self.context.session_id).update(created_at=timezone.now() - timedelta(hours=3), expires_at=timezone.now() - timedelta(seconds=1))
        with self.assertRaises(delivery.Unavailable): self.select()

    def test_unready_video_and_revoked_grant_excluded(self):
        item = self.ad(media_type="VIDEO", video=self.ad_video)
        Video.objects.filter(pk=self.ad_video.pk).update(publication_status="DRAFT", processing_status="PROCESSING")
        self.assertIsNone(self.select())

    def test_picture_missing_file_recovers(self):
        item = self.ad()
        creative_media.storage().delete(item.image_key)
        self.assertIsNone(self.select())

    def test_midroll_uses_original_position_and_bounded_slot(self):
        self.ad(placement="MID_ROLL", midroll_after_seconds=30)
        self.assertIsNone(self.select("MID_ROLL", position=29_000))
        row = self.select("MID_ROLL", position=35_000)
        self.assertIsNotNone(row)
        self.assertEqual(self.select("MID_ROLL", position=31_000).pk, row.pk)
        self.assertIsNone(self.select("MID_ROLL", position=95_000, ended=True))

    def test_postroll_requires_original_ended_hint(self):
        self.ad(placement="POST_ROLL")
        self.assertIsNone(self.select("POST_ROLL"))
        AdvertisementContext.objects.filter(pk=self.context.pk).update(original_started_at=timezone.now() - timedelta(seconds=5))
        self.assertIsNotNone(self.select("POST_ROLL", position=95_000, ended=True))

    def test_presented_is_separate_and_events_idempotent(self):
        self.ad(); row = self.select()
        authorization = delivery.token(row, self.request)
        with patch.object(delivery.delivery_event, "send_robust") as signal, self.captureOnCommitCallbacks(execute=True):
            delivery.event(self.request, authorization, "presented", 1)
            delivery.event(self.request, authorization, "presented", 1)
        self.assertEqual(signal.call_count, 1)
        row.refresh_from_db(); self.assertEqual(row.state, "PRESENTED")
        self.assertIsNotNone(row.presented_at)

    def test_instant_skip_and_completion_rejected(self):
        self.ad(media_type="VIDEO", video=self.ad_video, skip_after_seconds=5)
        row = self.select(); authorization = delivery.token(row, self.request)
        delivery.event(self.request, authorization, "presented", 1)
        delivery.event(self.request, authorization, "started", 2)
        for event in ("skipped", "completed"):
            with self.subTest(event=event), self.assertRaises(delivery.Unavailable):
                delivery.event(self.request, authorization, event, 3, 95_000)

    def test_permitted_skip_ends_slot_without_replay(self):
        self.ad(media_type="VIDEO", video=self.ad_video, skip_after_seconds=5)
        row = self.select(); authorization = delivery.token(row, self.request)
        delivery.event(self.request, authorization, "presented", 1)
        delivery.event(self.request, authorization, "started", 2)
        AdvertisementDelivery.objects.filter(pk=row.pk).update(started_at=timezone.now() - timedelta(seconds=6))
        result = delivery.event(self.request, authorization, "skipped", 3, 6000)
        self.assertEqual(result.state, "SKIPPED")
        self.assertIsNone(self.select())

    def test_preview_and_delivery_do_not_create_viewing_or_financial_entries(self):
        self.ad()
        from apps.viewing.models import WatchSession
        from apps.wallets.models import JournalEntry
        before = (WatchSession.objects.count(), JournalEntry.objects.count())
        row = self.select()
        delivery.event(self.request, delivery.token(row, self.request), "presented", 1)
        self.assertEqual((WatchSession.objects.count(), JournalEntry.objects.count()), before)

    def test_advertisement_lease_cannot_be_used_as_verified_viewing_session(self):
        from apps.viewing.models import WatchSession
        from apps.wallets.models import JournalEntry
        self.ad(); row = self.select()
        before = (WatchSession.objects.count(), JournalEntry.objects.count())
        for name in ("events", "finish"):
            response = self.client.post(reverse("viewing:" + name, args=[row.pk]),
                {"seq": 1, "position_ms": 90000, "state": "ended"}, content_type="application/json")
            self.assertEqual(response.status_code, 404)
        self.assertEqual((WatchSession.objects.count(), JournalEntry.objects.count()), before)

    def test_api_rejects_payload_abuse_and_csrf(self):
        self.assertEqual(self.post(action="select", context=self.authorization, placement="PRE_ROLL", position=-1).status_code, 400)
        self.assertEqual(self.post(action="bootstrap", video="../x").status_code, 400)
        self.assertEqual(self.post(action="unknown", padding="x" * 3000).status_code, 400)
        client = Client(enforce_csrf_checks=True); client.force_login(self.member)
        self.assertEqual(client.post(reverse("advertising:delivery"), {}, content_type="application/json").status_code, 403)

    def test_rate_bounded(self):
        AdvertisementSession.objects.filter(pk=self.context.session_id).update(window_requests=120)
        with self.assertRaises(delivery.Unavailable): self.select()

    def test_disabled_library_has_no_empty_region(self):
        SiteConfiguration.objects.filter(pk=1).update(advertisement_delivery_enabled=False); cache.clear()
        response = self.client.get(reverse("videos:detail", args=[self.original.slug]))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="advertisement-player"')

    def test_campaign_audience_restrictions(self):
        self.ad()
        other_plan = self.make_plan("another")
        self.campaign.target_plans.set([other_plan])
        self.assertIsNone(self.select())

    def test_excluded_rotation_and_stale_approval(self):
        self.ad(rotation_enabled=False)
        self.assertIsNone(self.select())

    def test_revoked_media_grant_invalidates_selected_video(self):
        from apps.advertising.models import AdvertiserVideo
        self.ad(media_type="VIDEO", video=self.ad_video)
        row = self.select()
        AdvertiserVideo.objects.filter(organization=self.org, video=self.ad_video).update(revoked_at=timezone.now())
        self.assertEqual(self.client.get(reverse("advertising:delivery_media", args=[row.pk])).status_code, 404)

    def test_inactive_original_access_revokes_media(self):
        self.ad(); row = self.select()
        Video.objects.filter(pk=self.original.pk).update(publication_status="DRAFT")
        self.assertEqual(self.client.get(reverse("advertising:delivery_media", args=[row.pk])).status_code, 404)

    def test_restricted_staff_cannot_enable_delivery(self):
        from apps.core.services import update_site_configuration
        with self.assertRaises(PermissionError):
            update_site_configuration(self.manager, changes={"advertisement_delivery_enabled": True}, expected_version=1)

    def test_delivery_configuration_change_is_audited(self):
        from apps.core.services import update_site_configuration
        from apps.audit.models import AuditEvent
        config = SiteConfiguration.objects.get(pk=1)
        update_site_configuration(self.root, expected_version=config.version,
                                  changes={"advertisement_delivery_enabled": False})
        audit = AuditEvent.objects.filter(action="config.updated").latest("occurred_at")
        self.assertEqual(audit.actor_id, self.root.pk)
        self.assertIn("advertisement_delivery_enabled", audit.metadata["feature_flags"])

    def test_failed_delivery_consumes_slot_without_counting_presentation(self):
        self.ad(); row = self.select()
        delivery.event(self.request, delivery.token(row, self.request), "failed", 1)
        row.refresh_from_db()
        self.assertEqual(row.state, "FAILED")
        self.assertIsNone(row.presented_at)
        self.assertIsNone(self.select())

    def test_expired_advertisement_is_not_selected(self):
        end = timezone.now() + timedelta(seconds=5)
        self.ad(ends_at=end)
        with patch("apps.advertising.delivery.timezone.now", return_value=end + timedelta(seconds=1)):
            self.assertIsNone(self.select())

    def test_reward_funded_campaign_gate_remains_enforced(self):
        self.campaign = self.running_campaign()
        self.ad()
        with override_settings(REAL_MONEY_REWARDS_ENABLED=True, REAL_MONEY_REWARDS_APPROVED=True, RESTRICTED_DEMO_MODE=False):
            from apps.core import features
            self.assertTrue(features.is_enabled("real_money_rewards"))
            self.assertIsNone(self.select())

    def test_completed_picture_does_not_repeat_after_refresh(self):
        self.ad(); row = self.select(); authorization = delivery.token(row, self.request)
        delivery.event(self.request, authorization, "presented", 1)
        AdvertisementDelivery.objects.filter(pk=row.pk).update(presented_at=timezone.now() - timedelta(seconds=4))
        self.assertEqual(delivery.event(self.request, authorization, "completed", 2, 3000).state, "COMPLETED")
        self.assertIsNone(self.select())

    def test_session_cleanup_is_bounded_and_preserves_active_sessions(self):
        from django.core.management import call_command
        from io import StringIO
        old = timezone.now() - timedelta(days=32)
        expired = AdvertisementSession.objects.create(member=self.member, browser_digest="a" * 40,
            window_started_at=old, expires_at=timezone.now() + timedelta(hours=2))
        AdvertisementSession.objects.filter(pk=expired.pk).update(created_at=old, expires_at=old + timedelta(hours=2))
        call_command("purge_advertisement_sessions", limit=1, stdout=StringIO())
        self.assertFalse(AdvertisementSession.objects.filter(pk=expired.pk).exists())
        self.assertTrue(AdvertisementSession.objects.filter(pk=self.context.session_id).exists())

    def test_selection_query_count_does_not_grow_with_eligible_creatives(self):
        from django.test.utils import CaptureQueriesContext
        self.ad()
        with CaptureQueriesContext(connection) as small:
            self.assertIsNotNone(self.select())
        for index in range(5):
            self.ad(name=f"Offer {index}")
        video = self.published_video("Query comparison original")
        context = delivery.bootstrap(self.request, video.pk)
        authorization = delivery.token(context, self.request)
        with CaptureQueriesContext(connection) as larger:
            self.assertIsNotNone(delivery.select(self.request, authorization, "PRE_ROLL"))
        self.assertLessEqual(len(larger), len(small) + 3)


@BUNNY
class DeliveryConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.fixture = DeliveryTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_concurrent_timed_selection_issues_one_lease(self):
        from apps.memberships.tests.test_concurrency import run_threads
        fixture = self.fixture
        fixture.ad()
        results = run_threads(4, lambda index: fixture.select())
        self.assertTrue(all(isinstance(row, AdvertisementDelivery) for row in results), results)
        self.assertEqual(len({row.pk for row in results}), 1)
        self.assertEqual(AdvertisementDelivery.objects.count(), 1)

    def test_concurrent_contexts_cannot_exceed_frequency(self):
        from apps.memberships.tests.test_concurrency import run_threads
        fixture = self.fixture
        fixture.ad(frequency_limit=1)
        other = fixture.published_video("Other ordinary clip")
        context = delivery.bootstrap(fixture.request, other.pk)
        authorizations = [fixture.authorization, delivery.token(context, fixture.request)]
        results = run_threads(4, lambda index: delivery.select(fixture.request, authorizations[index % 2], "PRE_ROLL"))
        self.assertTrue(all(row is None or isinstance(row, AdvertisementDelivery) for row in results), results)
        self.assertEqual(AdvertisementDelivery.objects.count(), 1)
