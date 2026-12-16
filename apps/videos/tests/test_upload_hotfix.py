"""Production upload regressions; all files live in isolated temporary storage."""
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from apps.videos import local_storage, services
from apps.videos.forms import VideoForm
from apps.videos.models import Video
from .test_local_storage import LocalStorageTestCase, mp4_bytes


class UploadHotfixTests(LocalStorageTestCase):
    def test_duplicate_archived_and_non_ascii_titles_get_unique_urls(self):
        for title in ("Repeated title", "影片", "x" * 150):
            first = self.make_video(title)
            services.archive(self.manager, first)
            second = self.make_video(title)
            self.assertNotEqual(first.slug, second.slug)
            self.assertLessEqual(len(second.slug), 160)
            self.assertTrue(second.slug)

    def test_edit_preserves_published_address_and_historical_category(self):
        video = services.publish(self.manager, self.upload())
        original = video.slug
        form = VideoForm({"title": "Changed title", "required_entitlement": "videos.standard"},
                         instance=video, local=True)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn("slug", form.fields)
        self.assertNotIn("category", form.fields)
        updated = services.update_video(self.manager, video, form.video_values())
        self.assertEqual(updated.slug, original)
        self.assertEqual(updated.category_id, video.category_id)

    def test_ajax_errors_are_exact_and_do_not_redirect(self):
        self.client.force_login(self.manager)
        response = self.client.post(reverse("administration:video_create"), {
            "title": "Invalid media", "required_entitlement": "videos.standard", "submit_action": "publish",
            "media": SimpleUploadedFile("bad.mp4", b"not an MP4", content_type="video/mp4"),
        }, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 422)
        self.assertIn("Upload an MP4", response.json()["errors"]["media"][0]["message"])
        video = Video.objects.get(title="Invalid media")
        self.assertEqual((video.provider_video_id, video.processing_status, video.publication_status),
                         ("", "PENDING", "DRAFT"))
        self.assertFalse(list(Path(self.storage).rglob("*.mp4")))

    def test_partial_file_write_is_removed(self):
        def broken_write(upload, destination):
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"partial file")
            raise OSError("Disk full during write")
        with patch.object(local_storage, "_write", side_effect=broken_write):
            with self.assertRaisesRegex(OSError, "Disk full"):
                self.upload()
        self.assertFalse(list(Path(self.storage).rglob("*.mp4")))

    def test_database_failure_removes_file_and_ready_state(self):
        video = self.make_video("Database rollback")
        with patch.object(local_storage, "record_business_event", side_effect=RuntimeError("audit failure")):
            with self.assertRaisesRegex(RuntimeError, "audit failure"):
                local_storage.store_upload(self.manager, video,
                    SimpleUploadedFile("real.mp4", mp4_bytes(), content_type="video/mp4"))
        video.refresh_from_db()
        self.assertEqual((video.provider_video_id, video.processing_status), ("", "PENDING"))
        self.assertFalse(list(Path(self.storage).rglob("*.mp4")))
