from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from apps.videos.checks import check_private_video_storage


class PrivateStorageCheckTests(SimpleTestCase):
    def test_public_directories_are_rejected(self):
        for directory in (settings.STATIC_ROOT, settings.MEDIA_ROOT, settings.BASE_DIR / "static"):
            with self.subTest(directory=directory), override_settings(VIDEO_LOCAL_ROOT=Path(directory) / "videos"):
                self.assertEqual([e.id for e in check_private_video_storage(None)], ["videos.E005"])

    @override_settings(VIDEO_LOCAL_ROOT=settings.BASE_DIR)
    def test_parent_of_public_media_directory_is_rejected(self):
        self.assertEqual([e.id for e in check_private_video_storage(None)], ["videos.E005"])

    @override_settings(VIDEO_LOCAL_ROOT=settings.BASE_DIR / "private" / "videos")
    def test_private_directory_is_accepted(self):
        self.assertEqual(check_private_video_storage(None), [])
