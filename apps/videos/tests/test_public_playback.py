"""SIM-03 public playback authorization; files and accounts are isolated test fixtures."""
import tempfile
from pathlib import Path

from django.test import override_settings
from django.urls import reverse

from apps.earnings.models import SessionReward
from apps.viewing.models import WatchSession
from apps.videos import discovery, public_playback, services
from apps.videos.models import Video
from .helpers import VideoTestCase


@override_settings(VIDEO_PROVIDER="local", RESTRICTED_DEMO_MODE=False)
class PublicPlaybackTests(VideoTestCase):
    def setUp(self):
        super().setUp()
        self.client.cookies["django_language"] = "en"
        self.video = self.make_video("Public access candidate")
        Video.objects.filter(pk=self.video.pk).update(
            provider_video_id="a" * 32, processing_status=Video.Processing.READY, duration_seconds=37)
        self.video.refresh_from_db()
        self.video = services.publish(self.manager, self.video)

    def local_file(self, folder):
        path = Path(folder) / "media" / f"{self.video.provider_video_id}.mp4"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"0123456789")
        return path

    def test_public_media_requires_activation_even_after_metadata_approval(self):
        self.assertFalse(self.video.public_playback)
        discovery.approve(self.manager, self.video)
        self.video.refresh_from_db()
        self.assertFalse(self.video.public_playback)
        url = reverse("videos:public_media", args=[self.video.pk])
        self.assertEqual(self.client.get(url).status_code, 403)

    def test_guest_video_and_range_requests_are_blocked(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(VIDEO_LOCAL_ROOT=folder):
            self.local_file(folder)
            discovery.approve(self.manager, self.video)
            public_playback.approve(self.manager, self.video)
            home = self.client.get("/")
            self.assertEqual(home.context["public_cards"][0].action_url, reverse("accounts:register"))
            response = self.client.get(reverse("videos:public_media", args=[self.video.pk]),
                                       HTTP_RANGE="bytes=2-5")
            self.assertEqual(response.status_code, 403)
            self.assertEqual(WatchSession.objects.count(), 0)
            self.assertEqual(SessionReward.objects.count(), 0)

    def test_revocation_keeps_media_protected(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(VIDEO_LOCAL_ROOT=folder):
            self.local_file(folder)
            public_playback.approve(self.manager, self.video)
            url = reverse("videos:public_media", args=[self.video.pk])
            self.assertEqual(self.client.get(url).status_code, 403)
            public_playback.revoke(self.manager, self.video)
            self.assertEqual(self.client.get(url).status_code, 403)

    def test_inactive_member_cannot_watch_public_video(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(VIDEO_LOCAL_ROOT=folder):
            self.local_file(folder)
            public_playback.approve(self.manager, self.video)
            self.client.force_login(self.member)
            self.assertNotEqual(self.client.get(reverse("videos:detail", args=[self.video.slug])).status_code, 200)
            self.assertEqual(self.client.get(reverse("videos:public_media", args=[self.video.pk])).status_code, 403)
            self.assertEqual(WatchSession.objects.count(), 0)
            self.assertEqual(SessionReward.objects.count(), 0)

    def test_active_member_can_watch_public_media_with_range(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(VIDEO_LOCAL_ROOT=folder):
            self.local_file(folder)
            self.active_membership()
            self.client.force_login(self.member)
            url = reverse("videos:public_media", args=[self.video.pk])
            response = self.client.get(url, HTTP_RANGE="bytes=2-5")
            self.assertEqual(response.status_code, 206)
            self.assertEqual(response["Content-Range"], "bytes 2-5/10")
            self.assertEqual(b"".join(response.streaming_content), b"2345")

    def test_public_permission_does_not_open_protected_member_media_route(self):
        public_playback.approve(self.manager, self.video)
        protected_url = reverse("videos:media", args=[self.video.provider_video_id])
        self.assertEqual(self.client.get(protected_url).status_code, 403)

    def test_disabled_category_revokes_activated_member_playback(self):
        self.active_membership()
        services.set_category_active(self.manager, self.category, False)
        self.video.refresh_from_db()
        self.assertEqual(services.playback_decision(self.member, self.video)[0], "unavailable")

    def test_public_route_cannot_serve_sponsor_only_media_to_activated_member(self):
        self.active_membership()
        self.client.force_login(self.member)
        Video.objects.filter(pk=self.video.pk).update(advertisement_only=True)
        url = reverse("videos:public_media", args=[self.video.pk])
        for headers in ({}, {"HTTP_RANGE": "bytes=0-3"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.client.get(url, **headers).status_code, 404)

    def test_only_authorized_publisher_can_approve_and_admin_post_requires_confirmation(self):
        with self.assertRaises(services.NotAuthorized):
            public_playback.approve(self.member, self.video)
        self.client.force_login(self.root)
        action = reverse("administration:video_action", args=[self.video.pk, "approve-playback"])
        self.client.post(action)
        self.video.refresh_from_db()
        self.assertFalse(self.video.public_playback)
        response = self.client.post(action, {"confirm": "yes"})
        self.assertRedirects(response, reverse("administration:video_detail", args=[self.video.pk]))
        self.video.refresh_from_db()
        self.assertTrue(self.video.public_playback)

    def test_unpublishing_revokes_playback_authorization(self):
        public_playback.approve(self.manager, self.video)
        self.video = services.unpublish(self.manager, self.video)
        self.assertFalse(self.video.public_playback)

    def test_draft_and_archived_video_cannot_be_approved(self):
        draft = self.make_video("Draft video")
        with self.assertRaises(services.InvalidState):
            public_playback.approve(self.manager, draft)
        services.archive(self.manager, self.video)
        with self.assertRaises(services.InvalidState):
            public_playback.approve(self.manager, self.video)
