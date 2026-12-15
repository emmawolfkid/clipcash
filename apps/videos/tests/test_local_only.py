"""Local-only runtime: retained historical adapters cannot make remote requests."""
from unittest.mock import patch

from django.test import override_settings

from apps.core.csp import _policy
from apps.videos import services
from apps.videos.providers import ProviderNotConfigured, default_provider_code, get_provider
from .helpers import VideoTestCase


@override_settings(VIDEO_PROVIDER="local", VIDEO_LEGACY_PROVIDER_TESTING=False)
class LocalOnlyTests(VideoTestCase):
    def test_new_videos_use_local_storage_even_with_a_stale_remote_choice(self):
        with override_settings(VIDEO_PROVIDER="bunny"):
            self.assertEqual(default_provider_code(), "LOCAL")
            self.assertEqual(self.make_video("Local upload").provider, "LOCAL")

    def test_remote_adapter_and_background_jobs_are_disabled(self):
        with override_settings(VIDEO_PROVIDER="bunny", VIDEO_LEGACY_PROVIDER_TESTING=True):
            video = self.published_video("Historical record")
        with patch("apps.videos.providers.bunny._OPENER.open") as remote:
            with self.assertRaises(ProviderNotConfigured):
                get_provider("BUNNY")
            self.assertEqual(services.sync_video(video.pk), "skipped")
            self.assertEqual(services.sweep_unfinished(), 0)
            self.assertFalse(video.is_playable)
            self.assertFalse(services.library_queryset().filter(pk=video.pk).exists())
            self.assertIsNone(services.staff_preview(self.manager, video))
            remote.assert_not_called()

    def test_public_policy_has_no_remote_hosting_permissions(self):
        policy = _policy()
        self.assertIn("frame-src 'none'", policy)
        self.assertIn("connect-src 'self'", policy)
        self.assertNotIn("bunny", policy)
        self.assertNotIn("mediadelivery", policy)
