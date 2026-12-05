"""Real Chromium acceptance against guarded test_clipcash; no external provider traffic.

Run only while no other test runner uses test_clipcash. The isolated fixtures
are flushed on startup; the temporary server is always stopped on exit.
"""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


def main():
    # Playwright's synchronous driver owns an event loop in this thread; all
    # ORM calls here are sequential fixture/assertion work on test_clipcash.
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    import django
    django.setup()
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection
    from django.test import Client, override_settings
    from django.test.testcases import LiveServerThread
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.utils import timezone
    from datetime import timedelta
    from PIL import Image, ImageDraw
    from playwright.sync_api import sync_playwright
    from config.test_runner import PostgreSQLTestRunner
    from apps.accounts.tests.helpers import make_user
    from apps.advertising.tests.helpers import AdvertisingTestCase
    from apps.advertising.models import Advertisement, Organization, Campaign
    from apps.advertising import services
    from apps.videos.providers.base import Playback
    from apps.videos.tests.helpers import BUNNY

    runner = PostgreSQLTestRunner(keepdb=False, interactive=False, verbosity=0)
    runner.setup_test_environment()
    old_config = runner.setup_databases(aliases={"default"})
    with connection.cursor() as cursor:
        cursor.execute("SELECT DATABASE()")
        assert cursor.fetchone()[0] == "test_clipcash"
    call_command("flush", interactive=False, verbosity=0)
    runner._restore_baseline_data()
    screenshots = ROOT / "docs/implementation/ads01-evidence"
    screenshots.mkdir(parents=True, exist_ok=True)
    results = []
    server = None
    try:
        with tempfile.TemporaryDirectory() as private, override_settings(
            ADVERTISEMENT_PRIVATE_ROOT=private, ALLOWED_HOSTS=["localhost", "127.0.0.1", "testserver"],
            SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False, SECURE_SSL_REDIRECT=False,
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", CONSOLE_DEFAULT_LANGUAGE="",
        ), BUNNY:
            fixture = AdvertisingTestCase()
            fixture.setUp()
            reviewer = make_user("ads-reviewer@example.com", role="SUPER_ADMIN")
            safe_provider = SimpleNamespace(playback=lambda *args, **kwargs: Playback(
                kind="video", url="/static/videos/clipcash-sample.webm"))
            with patch("apps.advertising.creatives.get_provider", return_value=safe_provider), patch(
                    "apps.videos.providers.bunny._OPENER.open", side_effect=AssertionError("External traffic forbidden")):
                server = LiveServerThread("127.0.0.1", StaticFilesHandler, port=8781)
                server.daemon = True
                server.start()
                server.is_ready.wait(15)
                if server.error:
                    raise server.error
                base = "http://127.0.0.1:8781"
                with sync_playwright() as playwright:
                    executable = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright/chromium-1234/chrome-win64/chrome.exe"
                    browser = playwright.chromium.launch(executable_path=str(executable), headless=True)

                    def account(user):
                        client = Client()
                        client.force_login(user)
                        context = browser.new_context(viewport={"width": 1366, "height": 900}, locale="en-GB")
                        context.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                                             "url": base}])
                        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base) else route.abort())
                        new_page = context.new_page()
                        new_page.emulate_media(reduced_motion="reduce")
                        return context, new_page

                    staff_context, page = account(fixture.root)
                    review_context, review = account(reviewer)
                    page.goto(base + "/manage/advertisers/new/")
                    for name, value in {"display_name": "Kijani Market", "legal_name": "Kijani Market Limited",
                                        "contact_email": "ads@kijani.example", "country": "TZ"}.items():
                        page.locator(f"[name={name}]").fill(value)
                    page.locator("form.form button[type=submit]").click()
                    page.wait_for_url("**/manage/advertisers/*/")
                    org = Organization.objects.get(display_name="Kijani Market")
                    assert not org.memberships.exists()
                    review.goto(base + f"/manage/advertisers/{org.pk}/")
                    review.locator("button[value=approve]").click()
                    org.refresh_from_db()
                    assert org.is_approved
                    page.goto(base + f"/manage/campaigns/new/?organization={org.pk}")
                    page.locator("[name=kind]").select_option("PROMOTIONAL")
                    page.locator("[name=name]").fill("Kijani December offers")
                    page.locator("[name=starts_at]").fill((timezone.localtime() - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M"))
                    page.locator("[name=ends_at]").fill((timezone.localtime() + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M"))
                    assert not page.locator("[name=max_views_per_member]").is_visible()
                    page.locator("button[type=submit]").last.click()
                    page.wait_for_url("**/manage/campaigns/*/")
                    campaign = Campaign.objects.get(organization=org)
                    page.locator("button", has_text="Submit for review").click()
                    review.goto(base + f"/manage/campaigns/{campaign.pk}/")
                    review.locator("button[value=approve]").click()
                    campaign.refresh_from_db()
                    assert campaign.status == "ACTIVE"
                    page.goto(base + f"/manage/advertisements/new/?campaign={campaign.pk}")
                    page.locator("[name=name]").fill("Kijani picture launch")
                    page.locator("[name=title]").fill("Fresh choices. Every day.")
                    page.locator("[name=description]").fill("Discover our latest offers at Kijani Market.")
                    image = Image.new("RGB", (1200, 675), "#122343")
                    draw = ImageDraw.Draw(image)
                    draw.rectangle((60, 70, 1140, 600), fill="#2453d4")
                    draw.text((120, 260), "KIJANI MARKET", fill="#ffcd32", font_size=64)
                    buffer = io.BytesIO()
                    image.save(buffer, format="PNG")
                    page.locator("[name=picture]").set_input_files({"name": "kijani.png", "mimeType": "image/png", "buffer": buffer.getvalue()})
                    page.locator("[name=cta_label]").fill("Explore offers")
                    page.locator("[name=destination_url]").fill("https://example.com/offers")
                    page.locator("[data-ad-form] button[type=submit]").click()
                    page.wait_for_url("**/manage/advertisements/*/")
                    item = Advertisement.objects.get(name="Kijani picture launch")
                    assert page.locator("img.ad-picture").evaluate("image => image.complete && image.naturalWidth === 1200")
                    page.locator("button[value=submit]").click()
                    assert page.locator("button[value=approve]").count() == 0
                    review.goto(base + f"/manage/advertisements/{item.pk}/")
                    review.locator("button[value=approve]").click()
                    review.locator("button[value=publish]").click()
                    item.refresh_from_db()
                    assert item.status == "PUBLISHED"
                    page.reload()
                    page.locator("button[value=pause]").click()
                    review.reload()
                    review.locator("button[value=resume]").click()
                    results.append("Browser registration, promotional campaign, picture upload, preview, independent review, publication, pause and resume passed")

                    page.goto(base + f"/manage/advertisements/new/?campaign={campaign.pk}")
                    page.get_by_role("link", name="Upload a promotional video", exact=True).click()
                    page.locator("[name=title]").fill("Kijani promotional clip")
                    page.get_by_role("button", name="Save and upload", exact=True).click()
                    page.wait_for_url("**/manage/videos/*/")
                    from apps.videos.models import Video
                    from apps.videos import services as videos
                    video = Video.objects.get(title="Kijani promotional clip")
                    assert video.advertisement_only and video.processing_status == "PENDING"
                    assert services.video_authorized(org, video)
                    page.goto(base + f"/manage/advertisements/new/?campaign={campaign.pk}")
                    page.locator("[name=media_type]").select_option("VIDEO")
                    page.locator("[name=name]").fill("Kijani video launch")
                    page.locator("[name=title]").fill("Meet Kijani Market")
                    page.locator("[name=video]").select_option(str(video.pk))
                    page.locator("[data-ad-form] button[type=submit]").click()
                    if "/new/" in page.url:
                        page.screenshot(path=str(screenshots / "video-form-validation.png"), full_page=True)
                        raise AssertionError(page.locator(".errorlist").all_text_contents())
                    page.wait_for_url("**/manage/advertisements/*/")
                    video_ad = Advertisement.objects.get(name="Kijani video launch")
                    page.locator("button[value=submit]").click()
                    video_ad.refresh_from_db()
                    assert video_ad.status == "DRAFT"
                    page.locator(".errorlist").wait_for()
                    assert "Approved, ready media is required." in page.locator(".errorlist").inner_text(), page.locator(".errorlist").inner_text()
                    # Existing provider test adapter represents processing completion;
                    # no real upload or provider request is performed.
                    video = fixture.make_ready(video)
                    videos.publish(reviewer, video)
                    page.goto(base + f"/manage/advertisements/{video_ad.pk}/")
                    assert page.locator("video").count() == 1
                    page.locator("video").evaluate("v => v.load()")
                    for _ in range(50):
                        if page.locator("video").evaluate("v => v.readyState >= 1"):
                            break
                        page.wait_for_timeout(100)
                    assert page.locator("video").evaluate("v => v.readyState >= 1")
                    page.locator("button[value=submit]").click()
                    review.goto(base + f"/manage/advertisements/{video_ad.pk}/")
                    review.locator("button[value=approve]").click()
                    review.locator("button[value=publish]").click()
                    video_ad.refresh_from_db()
                    assert video_ad.status == "PUBLISHED"
                    assert not videos.library_queryset().filter(pk=video.pk).exists()
                    results.append("Integrated video asset creation/selection, unready submission refusal, mocked processing, actual sample playback and independent publication passed")

                    pending_video = videos.create_video(fixture.root, title="Pending promotional upload acceptance", advertisement_only=True)
                    services.grant_video(fixture.root, org, pending_video)

                    paths = ["/manage/advertisements/", f"/manage/advertisers/{org.pk}/", f"/manage/campaigns/{campaign.pk}/",
                             f"/manage/advertisements/new/?campaign={campaign.pk}", f"/manage/advertisements/{item.pk}/",
                             f"/manage/advertisements/{video_ad.pk}/", f"/manage/videos/new/?advertiser={org.pk}",
                             f"/manage/videos/{pending_video.pk}/"]
                    for width in (320, 360, 375, 390, 414, 768, 1024, 1366, 1920):
                        page.set_viewport_size({"width": width, "height": 900})
                        for path in paths:
                            response = page.goto(base + path)
                            assert response.status == 200, (path, response.status)
                            overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                            assert not overflow, (width, path)
                        page.goto(base + f"/manage/advertisements/new/?campaign={campaign.pk}")
                        page.locator("[name=media_type]").select_option("VIDEO")
                        page.locator("[name=name]").fill("Invalid mid-roll acceptance")
                        page.locator("[name=title]").fill("Configuration validation")
                        page.locator("[name=video]").select_option(str(video.pk))
                        page.locator("[name=placement]").select_option("MID_ROLL")
                        page.locator("[data-ad-form] details summary").click()
                        assert page.locator("[name=skip_after_seconds]").is_visible()
                        assert page.locator("[name=midroll_after_seconds]").is_visible()
                        assert not page.locator("[name=picture]").is_visible()
                        assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth"), (width, "video configuration")
                        if width in (390, 1366):
                            page.evaluate("window.scrollTo(0, 0)")
                            page.screenshot(path=str(screenshots / f"video-configuration-{width}.png"), full_page=True)
                        page.locator("[name=midroll_after_seconds]").fill("10")
                        page.locator("[data-ad-form] button[type=submit]").click()
                        page.locator(".errorlist").first.wait_for()
                        assert page.locator("[data-ad-form] details").get_attribute("open") is not None
                        assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth"), (width, "validation messages")
                        if width in (390, 1366):
                            page.goto(base + f"/manage/advertisements/{item.pk}/")
                            page.screenshot(path=str(screenshots / f"picture-preview-{width}.png"), full_page=True)
                            page.goto(base + f"/manage/advertisements/new/?campaign={campaign.pk}")
                            page.screenshot(path=str(screenshots / f"advertisement-form-{width}.png"), full_page=True)
                            page.goto(base + "/manage/advertisements/")
                            page.screenshot(path=str(screenshots / f"advertisements-{width}.png"), full_page=True)
                    results.append("All eight management/upload pages, video configuration and validation messages passed all nine requested widths")
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.goto(base + "/manage/advertisements/")
                    toggle = page.locator(".site-menu-toggle")
                    assert toggle.get_attribute("aria-expanded") == "false"
                    toggle.click()
                    assert toggle.get_attribute("aria-expanded") == "true"
                    page.locator(".drawer-close").click()
                    assert toggle.get_attribute("aria-expanded") == "false"
                    page.goto(base + f"/manage/advertisements/new/?campaign={campaign.pk}")
                    page.locator("[name=name]").fill("Mobile administrator picture")
                    page.locator("[name=title]").fill("A complete mobile workflow")
                    page.locator("[name=picture]").set_input_files({"name": "mobile.png", "mimeType": "image/png", "buffer": buffer.getvalue()})
                    page.locator("[data-ad-form] button[type=submit]").click()
                    page.wait_for_url("**/manage/advertisements/*/")
                    mobile_ad = Advertisement.objects.get(name="Mobile administrator picture")
                    page.locator("button[value=submit]").click()
                    review.set_viewport_size({"width": 390, "height": 844})
                    review.goto(base + f"/manage/advertisements/{mobile_ad.pk}/")
                    review.locator("button[value=approve]").click()
                    review.locator("button[value=publish]").click()
                    mobile_ad.refresh_from_db()
                    assert mobile_ad.status == "PUBLISHED"
                    results.append("Mobile navigation and complete mobile picture creation, review and publication passed")
                    staff_context.add_cookies([{"name": settings.LANGUAGE_COOKIE_NAME, "value": "sw", "url": base}])
                    page.set_viewport_size({"width": 1366, "height": 900})
                    page.goto(base + "/manage/advertisements/")
                    assert page.locator("h1").inner_text() == "Matangazo"
                    page.screenshot(path=str(screenshots / "advertisements-sw-1366.png"), full_page=True)
                    results.append("Kiswahili listing verified")
                    for width in (390, 1366):
                        page.set_viewport_size({"width": width, "height": 900})
                        for path in paths:
                            assert page.goto(base + path).status == 200
                            assert not page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                    results.append("All eight management/upload pages rendered in Kiswahili on mobile and desktop")
                    owner_context, owner_page = account(fixture.owner)
                    response = owner_page.goto(base + f"/advertisers/advertisements/{item.pk}/")
                    assert response.status == 404
                    response = owner_page.goto(base + f"/advertisers/advertisements/{item.pk}/picture/")
                    assert response.status == 404
                    restricted_context, restricted = account(fixture.manager)
                    response = restricted.goto(base + "/manage/advertisements/")
                    assert response.status == 403
                    results.append("Cross-organization record/media isolation and restricted staff verified")
                    browser.close()
                (screenshots / "browser-results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
                print(json.dumps(results, indent=2))
    finally:
        if server:
            server.terminate()
            server.join(timeout=10)
        # Leave the shared guarded test database clean for subsequent suites.
        with connection.cursor() as cursor:
            cursor.execute("SELECT DATABASE()")
            assert cursor.fetchone()[0] == "test_clipcash"
        call_command("flush", interactive=False, verbosity=0)
        runner.teardown_databases(old_config)
        runner.teardown_test_environment()


if __name__ == "__main__":
    main()
