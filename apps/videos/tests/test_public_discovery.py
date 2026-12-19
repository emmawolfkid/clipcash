"""SIM-02 public disclosure boundary; all records/files belong to isolated tests."""
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from apps.audit.models import AuditEvent
from apps.core.models import SiteConfiguration
from apps.videos import discovery, services
from apps.videos.models import Video
from .helpers import VideoTestCase


@override_settings(VIDEO_PROVIDER="local", RESTRICTED_DEMO_MODE=False)
class PublicDiscoveryTests(VideoTestCase):
    def setUp(self):
        super().setUp()
        self.client.cookies["django_language"] = "en"
        self.video = self.make_video("Approved real title")
        Video.objects.filter(pk=self.video.pk).update(
            provider_video_id="a" * 32, processing_status="READY", duration_seconds=65)
        self.video.refresh_from_db()
        self.video = services.publish(self.manager, self.video)

    def approve(self):
        self.video = discovery.approve(self.manager, self.video)

    def test_published_does_not_mean_public(self):
        self.assertContains(self.client.get("/"), self.video.title)

    def test_database_default_is_private_for_older_writers(self):
        from django.db import connection

        self.approve()
        with connection.cursor() as cursor:
            cursor.execute("UPDATE videos_video SET public_discovery = DEFAULT WHERE slug = %s", [self.video.slug])
        self.video.refresh_from_db()
        self.assertFalse(self.video.public_discovery)

    def test_only_approved_metadata_no_playback_or_private_identifiers(self):
        self.approve()
        with patch("apps.videos.services.authorize_playback", side_effect=AssertionError("playback called")):
            response = self.client.get("/")
        self.assertContains(response, self.video.title)
        self.assertContains(response, "1:05")
        self.assertContains(response, reverse("accounts:register"))
        for private in (self.video.provider_video_id, "provider_library_id", "/watch/session/", "?t="):
            self.assertNotContains(response, private)
        self.assertEqual(len(response.context["public_cards"]), 1)

    def test_draft_unpublish_archive_and_demo_never_disclose(self):
        self.approve()
        services.unpublish(self.manager, self.video)
        self.assertNotContains(self.client.get("/"), self.video.title)
        with self.assertRaises(services.InvalidState):
            discovery.approve(self.manager, self.video)
        Video.objects.filter(pk=self.video.pk).update(provider="DEMO")
        self.assertNotContains(self.client.get("/"), self.video.title)

    def test_advertisement_and_disabled_category_excluded(self):
        self.approve()
        Video.objects.filter(pk=self.video.pk).update(advertisement_only=True)
        self.assertNotContains(self.client.get("/"), self.video.title)
        Video.objects.filter(pk=self.video.pk).update(advertisement_only=False)
        services.set_category_active(self.manager, self.category, False)
        self.assertNotContains(self.client.get("/"), self.video.title)

    def test_advertiser_grant_revokes_public_eligibility_even_after_approval(self):
        from apps.advertising.models import AdvertiserVideo, Organization

        self.approve()
        organization = Organization.objects.create(display_name="Private advertiser", legal_name="Private Ltd",
                                                   contact_email="private@example.com", created_by=self.root)
        AdvertiserVideo.objects.create(organization=organization, video=self.video, granted_by=self.root)
        self.assertNotContains(self.client.get("/"), self.video.title)
        self.assertEqual(self.client.get(reverse("videos:public_thumbnail", args=[self.video.pk])).status_code, 404)
        with self.assertRaises(services.InvalidState):
            discovery.approve(self.manager, self.video)

    def test_feature_off_hides_approved_metadata(self):
        self.approve()
        SiteConfiguration.objects.filter(pk=1).update(videos_enabled=False)
        cache.clear()
        self.assertNotContains(self.client.get("/"), self.video.title)

    def test_closed_registration_uses_login_and_disabled_membership_uses_account(self):
        self.approve()
        SiteConfiguration.objects.filter(pk=1).update(registration_enabled=False)
        cache.clear()
        self.assertEqual(self.client.get("/").context["public_cards"][0].action_url,
                         reverse("accounts:login"))
        self.client.force_login(self.member)
        SiteConfiguration.objects.filter(pk=1).update(memberships_enabled=False)
        cache.clear()
        self.assertEqual(self.client.get("/").context["public_cards"][0].action_url, reverse("dashboard"))

    def test_metadata_edit_revokes_approval(self):
        services.update_video(self.manager, self.video, {"title": "Changed private title"})
        self.video.refresh_from_db()
        self.assertFalse(self.video.public_discovery)
        self.assertContains(self.client.get("/"), "Changed private title")

    def test_only_publisher_can_approve_and_action_requires_confirmation(self):
        with self.assertRaises(services.NotAuthorized):
            discovery.approve(self.member, self.video)
        self.client.force_login(self.manager)
        url = reverse("administration:video_action", args=[self.video.pk, "approve-discovery"])
        self.client.post(url)
        self.video.refresh_from_db()
        self.assertFalse(self.video.public_discovery)
        self.client.post(url, {"confirm": "yes"})
        self.video.refresh_from_db()
        self.assertTrue(self.video.public_discovery)
        self.assertTrue(AuditEvent.objects.filter(action="video.public_discovery.changed").exists())

    def test_inactive_membership_action_keeps_protected_catalogue(self):
        self.approve()
        self.client.force_login(self.member)
        response = self.client.get("/")
        self.assertContains(response, self.video.title)
        self.assertEqual(response.context["public_cards"][0].action_url, reverse("memberships:mine"))
        self.assertNotEqual(self.client.get(reverse("videos:detail", args=[self.video.slug])).status_code, 200)

    def test_active_member_action_uses_existing_protected_detail(self):
        self.active_membership()
        self.approve()
        self.client.force_login(self.member)
        response = self.client.get("/")
        self.assertEqual(response.context["public_cards"][0].action_url,
                         reverse("videos:detail", args=[self.video.slug]))
        self.assertEqual(response["Cache-Control"], "private, no-store")

    def test_archived_videos_never_disclose(self):
        self.approve()
        services.archive(self.manager, self.video)
        self.assertNotContains(self.client.get("/"), self.video.title)

    def test_published_bunny_and_demo_are_excluded_even_with_a_stale_approval(self):
        for provider in ("bunny", "demo"):
            with override_settings(VIDEO_PROVIDER=provider, VIDEO_DEMO_ALLOWED=True):
                video = self.make_video("Private " + provider)
                if provider == "bunny":
                    video = self.make_ready(video)
                video = services.publish(self.manager, video)
                Video.objects.filter(pk=video.pk).update(public_discovery=True)
                self.assertNotContains(self.client.get("/"), video.title)

    def test_pagination_is_bounded_and_invalid_page_is_safe(self):
        self.approve()
        for number in range(12):
            video = self.make_video(f"Acceptance video {number + 1}")
            Video.objects.filter(pk=video.pk).update(provider_video_id=f"{number + 1:032x}", processing_status="READY")
            video.refresh_from_db()
            video = services.publish(self.manager, video)
            discovery.approve(self.manager, video)
        response = self.client.get("/?page=not-a-page")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["public_cards"]), 12)
        self.assertEqual(response.context["discovery_page"].paginator.count, 13)
        self.assertEqual(len(self.client.get("/?page=2").context["public_cards"]), 1)

    def test_thumbnail_rechecks_publication_and_never_streams_video(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(VIDEO_LOCAL_ROOT=folder):
            name = "a" * 32 + ".png"
            path = Path(folder) / "thumbnails"
            path.mkdir()
            (path / name).write_bytes(b"\x89PNG\r\n\x1a\n")
            Video.objects.filter(pk=self.video.pk).update(thumbnail_file=name)
            url = reverse("videos:public_thumbnail", args=[self.video.pk])
            self.assertEqual(self.client.get(url).status_code, 200)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(response["Cache-Control"], "no-store")
            self.assertEqual(b"".join(response.streaming_content), b"\x89PNG\r\n\x1a\n")
            discovery.hide(self.manager, self.video)
            # SIM-05: published library metadata does not require separate discovery approval.
            self.assertEqual(self.client.get(url).status_code, 200)
            services.unpublish(self.manager, self.video)
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_homepage_is_read_only_and_escapes_title(self):
        from apps.wallets.models import JournalEntry
        from apps.viewing.models import WatchSession

        self.video = services.update_video(self.manager, self.video, {"title": "<script>private</script>"})
        self.approve()
        before = AuditEvent.objects.count()
        financial_before = (JournalEntry.objects.count(), WatchSession.objects.count())
        response = self.client.get("/")
        self.assertContains(response, "&lt;script&gt;private&lt;/script&gt;")
        self.assertNotContains(response, "<script>private</script>")
        self.assertEqual(AuditEvent.objects.count(), before)
        self.assertEqual((JournalEntry.objects.count(), WatchSession.objects.count()), financial_before)

    def test_public_default_swahili_and_explicit_english_wins(self):
        self.client.cookies.clear()
        response = self.client.get("/", HTTP_ACCEPT_LANGUAGE="en")
        self.assertEqual(response["Content-Language"], "sw")
        self.assertContains(response, "Tazama video na upate malipo.")
        self.client.post(reverse("set_language"), {"language": "en", "next": "/"})
        self.assertEqual(self.client.get("/", HTTP_ACCEPT_LANGUAGE="sw")["Content-Language"], "en")

    @override_settings(REAL_MONEY_REWARDS_ENABLED=True, REAL_MONEY_REWARDS_APPROVED=True,
                       WITHDRAWALS_ENABLED=True, WITHDRAWALS_APPROVED=True)
    def test_financial_copy_tracks_independent_features(self):
        response = self.client.get("/")
        self.assertContains(response, "Discover videos on ClipCash.")
        self.assertContains(response, "Account activation is required")
        self.assertNotContains(response, "Watch videos. Earn rewards.")
        self.assertNotContains(response, "Cash rewards are not available")
        self.assertContains(response, "Withdrawals are subject to")
        self.assertNotContains(response, "TZS 0")
