import io
import tempfile
from datetime import timedelta
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.test import TransactionTestCase
from django.db import connection, connections, transaction, DatabaseError
from django.urls import reverse
from django.utils import timezone, translation
from PIL import Image

from apps.audit.models import AuditEvent
from apps.advertising import creatives, creative_media, services
from apps.advertising.models import Advertisement, Campaign
from apps.videos import services as videos
from .helpers import AdvertisingTestCase, make_user


def picture(format="PNG", size=(320, 180)):
    buffer = io.BytesIO()
    Image.new("RGB", size, "royalblue").save(buffer, format=format)
    return SimpleUploadedFile("unsafe-name.exe", buffer.getvalue(), content_type="text/html")


class AdvertisementTests(AdvertisingTestCase):
    def setUp(self):
        super().setUp()
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        setting = override_settings(ADVERTISEMENT_PRIVATE_ROOT=self.directory.name)
        setting.enable()
        self.addCleanup(setting.disable)
        self.campaign = self.running_campaign()

    def values(self, **changes):
        return {"name": "Summer picture", "title": "Discover our offer", "media_type": "PICTURE",
                "placement": "BANNER", "starts_at": self.campaign.starts_at,
                "ends_at": self.campaign.ends_at, **changes}

    def create(self, actor=None, **changes):
        return creatives.save(actor or self.owner, self.campaign, self.values(**changes), picture=picture())

    def move(self, item, action, actor=None, **kwargs):
        return creatives.transition(actor or self.root, item, action, expected_revision=item.revision,
                                   expected_status=item.status, **kwargs)

    def published(self):
        item = self.move(self.create(), "submit", self.owner)
        return self.move(self.move(item, "approve"), "publish")

    def test_picture_normalized_and_persisted(self):
        item = self.create()
        item.refresh_from_db()
        self.assertEqual(item.status, "DRAFT")
        self.assertEqual(item.display_seconds, 10)
        self.assertEqual(item.frequency_limit, 3)
        self.assertRegex(item.image_key, r"^[a-f0-9]{32}\.jpg$")
        with creative_media.storage().open(item.image_key) as file:
            image = Image.open(file)
            self.assertEqual(image.format, "JPEG")
            self.assertFalse(image.getexif())

    def test_invalid_and_oversized_media(self):
        for data in (b"<html>hello</html>", b"<svg/>", b"MZexe", b"not an image"):
            with self.subTest(data=data), self.assertRaises(ValidationError):
                creative_media.normalize_image(SimpleUploadedFile("picture.jpg", data))
        for size in ((1, 100), (4097, 64)):
            with self.subTest(size=size), self.assertRaises(ValidationError):
                creative_media.normalize_image(picture(size=size))
        with override_settings(ADVERTISEMENT_IMAGE_MAX_BYTES=10), self.assertRaises(ValidationError):
            creative_media.normalize_image(picture())

    def test_supported_formats(self):
        for format in ("JPEG", "PNG", "WEBP"):
            with self.subTest(format=format):
                self.assertTrue(creative_media.normalize_image(picture(format)))

    def test_bombs_and_animation_rejected_and_metadata_removed(self):
        for error in (Image.DecompressionBombError, Image.DecompressionBombWarning):
            with self.subTest(error=error), patch("apps.advertising.creative_media.Image.open", side_effect=error), self.assertRaises(ValidationError):
                creative_media.normalize_image(picture())
        from PIL.PngImagePlugin import PngInfo
        metadata = PngInfo()
        metadata.add_text("Comment", "private metadata must be stripped")
        buffer = io.BytesIO()
        Image.new("RGB", (100, 100)).save(buffer, format="PNG", pnginfo=metadata)
        clean = creative_media.normalize_image(SimpleUploadedFile("metadata.png", buffer.getvalue()))
        self.assertNotIn(b"private metadata", clean)

    def test_video_preview_uses_provider_without_viewing_signal(self):
        item = creatives.save(self.owner, self.campaign, self.values(media_type="VIDEO", placement="PRE_ROLL", video=self.ad_video))
        with patch("apps.videos.services.playback_authorized.send") as signal:
            self.assertIsNotNone(creatives.preview(self.owner, item))
            signal.assert_not_called()

    def test_preview_reloads_authorized_media_instead_of_trusting_caller_object(self):
        item = self.create()
        rival = make_user("preview-rival@example.com")
        org = self.make_org(rival, "Preview rival")
        services.review_organization(self.root, org, "approve", expected_status="PENDING")
        video = self.published_video("Foreign private preview")
        services.grant_video(self.root, org, video)
        campaign = self.make_campaign(user=rival, org=org, video=video)
        item.campaign = campaign
        item.video = video
        item.media_type = "VIDEO"
        with patch("apps.advertising.creatives.get_provider") as provider:
            self.assertIsNone(creatives.preview(self.owner, item))
            provider.assert_not_called()

    def test_url_schedule_and_placement_validation(self):
        cases = [{"destination_url": url, "cta_label": "Visit"} for url in
                 ("javascript:alert(1)", "data:text/html,test", "//example.com", "https://user:pass@example.com")]
        cases += [{"ends_at": self.campaign.ends_at + timedelta(seconds=1)},
                  {"placement": "MID_ROLL"}, {"skip_after_seconds": 5},
                  {"frequency_limit": 11}, {"priority": 1001}, {"display_seconds": 2},
                  {"destination_url": "https://example.com"}]
        for values in cases:
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self.create(**values)
        self.assertEqual(Advertisement.objects.count(), 0)

    def test_review_publication_and_lifecycle(self):
        item = self.published()
        self.assertEqual(item.status, "PUBLISHED")
        item = self.move(item, "pause", self.owner)
        self.assertEqual(creatives.delivery_eligibility(item, placement="BANNER").reason, "not_published")
        item = self.move(item, "resume")
        self.assertEqual(creatives.delivery_eligibility(item, placement="BANNER").reason, "delivery_not_enabled")
        item = self.move(item, "end", self.owner)
        item = self.move(item, "archive", self.owner)
        with self.assertRaises(services.InvalidState):
            self.move(item, "resume")
        self.assertEqual(item.status, "ARCHIVED")
        event = AuditEvent.objects.get(target_id=str(item.pk), action="advertisement.approve")
        self.assertEqual(event.actor_id, self.root.pk)

    def test_independent_review_last_editor_and_creator(self):
        item = self.move(self.create(actor=self.root), "submit", self.root)
        with self.assertRaises(services.NotAuthorized):
            self.move(item, "approve")
        item = self.move(item, "reopen", self.root)
        item = creatives.save(self.owner, self.campaign, self.values(title="Changed"), item=item, expected_revision=item.revision)
        item = self.move(item, "submit", self.owner)
        with self.assertRaises(services.NotAuthorized):
            self.move(item, "approve")

    def test_no_media_or_missing_campaign_approval(self):
        item = creatives.save(self.owner, self.campaign, self.values())
        with self.assertRaises(services.InvalidState):
            self.move(item, "submit", self.owner)
        item = self.create()
        services.pause_campaign(self.owner, self.campaign)
        with self.assertRaises(services.InvalidState):
            self.move(item, "submit", self.owner)

    def test_video_readiness_and_authorization(self):
        item = creatives.save(self.owner, self.campaign, self.values(media_type="VIDEO", placement="PRE_ROLL", video=self.ad_video,
                                                                   skip_after_seconds=5))
        item = self.move(item, "submit", self.owner)
        item = self.move(item, "approve")
        videos.unpublish(self.root, self.ad_video)
        with self.assertRaises(services.InvalidState):
            self.move(item, "publish")
        foreign = self.published_video("Other")
        with self.assertRaises(ValidationError):
            creatives.save(self.owner, self.campaign, self.values(media_type="VIDEO", placement="PRE_ROLL", video=foreign))

    def test_video_banner_rejected(self):
        with self.assertRaises(ValidationError):
            creatives.save(self.owner, self.campaign, self.values(media_type="VIDEO", video=self.ad_video))

    def test_stale_transition_and_edit(self):
        item = self.create()
        stale = Advertisement.objects.get(pk=item.pk)
        item = self.move(item, "submit", self.owner)
        with self.assertRaises(services.StaleDecision):
            self.move(stale, "submit", self.owner)
        with self.assertRaises(services.StaleDecision):
            creatives.save(self.owner, self.campaign, self.values(), item=stale, expected_revision=1)

    def test_tenant_isolation_and_draft_media(self):
        item = self.create()
        stranger = make_user("other-advertiser@example.com")
        for actor, status in ((self.owner, 200), (self.root, 200), (stranger, 404)):
            self.client.force_login(actor)
            prefix = "administration" if actor == self.root else "advertising"
            response = self.client.get(reverse(prefix + ":advertisement_media", args=[item.pk]))
            self.assertEqual(response.status_code, status)
            if status == 200:
                self.assertEqual(response["Cache-Control"], "private, no-store")
                self.assertTrue(b"".join(response.streaming_content).startswith(b"\xff\xd8"))
        self.assertFalse(creatives.visible_to(stranger).exists())
        with self.assertRaises(services.NotAuthorized):
            self.create(actor=stranger)
        with self.assertRaises(services.NotAuthorized):
            self.move(item, "approve", self.owner)

    def test_preview_has_no_business_side_effects(self):
        item = self.create()
        count = AuditEvent.objects.count()
        self.client.force_login(self.owner)
        response = self.client.get(reverse("advertising:advertisement", args=[item.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Summer picture")
        self.assertEqual(AuditEvent.objects.count(), count)
        from apps.viewing.models import WatchSession
        from apps.wallets.models import JournalEntry
        self.assertFalse(WatchSession.objects.exists())
        self.assertFalse(JournalEntry.objects.exists())

    def test_english_and_swahili_pages(self):
        item = self.create()
        self.client.force_login(self.root)
        for language in ("en", "sw"):
            with translation.override(language):
                for name, args in (("advertisements", []), ("advertisement", [item.pk]), ("advertisement_edit", [item.pk])):
                    response = self.client.get(reverse("administration:" + name, args=args))
                    self.assertEqual(response.status_code, 200)

    def test_promotional_campaign_no_video_or_reward_figures(self):
        campaign = self.make_campaign(kind="PROMOTIONAL", video=None, demo_budget_amount=0, demo_reward_per_view=0)
        campaign = services.submit_campaign(self.owner, campaign)
        campaign = services.approve_campaign(self.root, campaign, expected_revision=1)
        self.assertEqual(campaign.status, "ACTIVE")
        self.assertIsNone(campaign.video_id)
        self.assertFalse(services.campaign_eligibility(campaign).eligible)

    def test_new_advertisement_only_video_excluded_from_library(self):
        video = videos.create_video(self.root, title="Only advertising", advertisement_only=True)
        self.assertTrue(video.advertisement_only)
        self.assertFalse(videos.library_queryset().filter(pk=video.pk).exists())
        self.assertNotEqual(videos.playback_decision(self.owner, video)[0], "ok")
        video = videos.publish(self.root, self.make_ready(video))
        services.grant_video(self.root, self.org, video)
        with self.assertRaises(ValidationError):
            self.make_campaign(video=video)

    def test_funding_gate_and_preview_are_separate(self):
        item = self.create()
        with override_settings(REAL_MONEY_REWARDS_ENABLED=True, REAL_MONEY_REWARDS_APPROVED=True,
                               RESTRICTED_DEMO_MODE=False):
            self.assertTrue(creatives.publication_blocker(item))
            with self.assertRaises(services.InvalidState):
                self.move(item, "submit", self.owner)
            self.assertIsNone(creatives.preview(self.owner, item))

    def test_replacement_preserves_shared_image_and_invalid_upload_preserves_original(self):
        item = self.create()
        old = item.image_key
        shared = self.create()
        Advertisement.objects.filter(pk=shared.pk).update(image_key=old)
        with self.captureOnCommitCallbacks(execute=True):
            item = creatives.save(self.owner, self.campaign, self.values(), item=item,
                                  expected_revision=item.revision, picture=picture())
        self.assertTrue(creative_media.storage().exists(old))
        current = item.image_key
        with self.assertRaises(ValidationError):
            creatives.save(self.owner, self.campaign, self.values(), item=item, expected_revision=item.revision,
                           picture=SimpleUploadedFile("bad.png", b"bad"))
        item.refresh_from_db()
        self.assertEqual(item.image_key, current)

    def test_rejected_expired_and_unready_never_deliver(self):
        item = self.create()
        item = self.move(item, "submit", self.owner)
        item = self.move(item, "reject", reason="Please correct the offer")
        self.assertFalse(creatives.delivery_eligibility(item, placement="BANNER").eligible)
        item = self.published()
        self.assertEqual(creatives.delivery_eligibility(item, placement="BANNER", now=item.ends_at).reason, "outside_schedule")
        creative_media.storage().delete(item.image_key)
        self.assertEqual(creatives.delivery_eligibility(item, placement="BANNER").reason, "configuration_unavailable")

    def test_database_prevents_reviewed_configuration_changes_and_invalid_transitions(self):
        item = self.published()
        for values in ({"title": "Changed without review"}, {"status": "DRAFT"}, {"campaign": self.make_campaign()}):
            with self.subTest(values=values), self.assertRaises(DatabaseError), transaction.atomic():
                Advertisement.objects.filter(pk=item.pk).update(**values)


class ConcurrentAdvertisementTests(TransactionTestCase):
    def test_conflicting_transitions_have_one_winner(self):
        from apps.videos.tests.helpers import BUNNY
        with BUNNY, tempfile.TemporaryDirectory() as directory, override_settings(ADVERTISEMENT_PRIVATE_ROOT=directory):
            fixture = AdvertisingTestCase()
            fixture.setUp()
            campaign = fixture.running_campaign()
            item = creatives.save(fixture.owner, campaign, {"name": "Concurrent", "title": "Concurrent",
                "media_type": "PICTURE", "placement": "BANNER", "starts_at": campaign.starts_at,
                "ends_at": campaign.ends_at}, picture=picture())
            for action, actor in (("submit", fixture.owner), ("approve", fixture.root), ("publish", fixture.root)):
                item = creatives.transition(actor, item, action, expected_revision=item.revision, expected_status=item.status)
            barrier = Barrier(2)

            def pause_once(_):
                try:
                    current = Advertisement.objects.get(pk=item.pk)
                    barrier.wait(timeout=10)
                    try:
                        creatives.transition(fixture.root, current, "pause", expected_revision=current.revision,
                                             expected_status=current.status)
                        return "paused"
                    except services.StaleDecision:
                        return "stale"
                finally:
                    connections.close_all()

            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertCountEqual(list(pool.map(pause_once, range(2))), ["paused", "stale"])
            item.refresh_from_db()
            self.assertEqual(item.status, "PAUSED")
            self.assertEqual(AuditEvent.objects.filter(target_id=str(item.pk), action="advertisement.pause").count(), 1)
