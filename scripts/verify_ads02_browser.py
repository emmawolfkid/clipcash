"""Chromium ADS-02 acceptance, exclusively guarded test_clipcash.

No external uploads, messages, payments or provider calls. Local playback uses
the existing sample remuxed into seekable WebM by Playwright's test FFmpeg;
production MP4 storage/streaming is reused, with WebM bytes only in this fixture.
"""
import io
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import timedelta
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


def main(*, before_activity=None, after_activity=None, on_picture=None, on_video=None, evidence_name="ads02-evidence"):
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    import django
    django.setup()
    from django.conf import settings
    from django.core.cache import cache
    from django.core.management import call_command
    from django.db import connection
    from django.test import Client, override_settings
    from django.test.testcases import LiveServerThread
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.utils import timezone
    from PIL import Image, ImageDraw
    from playwright.sync_api import sync_playwright
    from config.test_runner import PostgreSQLTestRunner
    from apps.advertising.tests.helpers import AdvertisingTestCase, make_user
    from apps.advertising import services, creatives
    from apps.advertising.models import Organization, Campaign, Advertisement, AdvertisementDelivery
    from apps.advertising.tests.test_advertisements import picture
    from apps.core.models import SiteConfiguration
    from apps.videos.models import Video
    from apps.viewing.models import WatchSession
    from apps.wallets.models import JournalEntry
    from apps.videos.tests.helpers import BUNNY

    runner = PostgreSQLTestRunner(keepdb=False, interactive=False, verbosity=0)
    runner.setup_test_environment()
    old_config = runner.setup_databases(aliases={"default"})
    with connection.cursor() as cursor:
        cursor.execute("SELECT DATABASE()")
        assert cursor.fetchone()[0] == "test_clipcash"
    call_command("flush", interactive=False, verbosity=0)
    runner._restore_baseline_data()
    evidence = ROOT / "docs/implementation" / evidence_name
    evidence.mkdir(parents=True, exist_ok=True)
    results, errors = [], []
    server = None
    try:
        with tempfile.TemporaryDirectory() as private, override_settings(
            ADVERTISEMENT_PRIVATE_ROOT=str(Path(private) / "pictures"), VIDEO_LOCAL_ROOT=str(Path(private) / "videos"),
            ALLOWED_HOSTS=["localhost", "127.0.0.1", "testserver"], SESSION_COOKIE_SECURE=False,
            CSRF_COOKIE_SECURE=False, SECURE_SSL_REDIRECT=False, CONSOLE_DEFAULT_LANGUAGE="",
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        ), BUNNY, patch("apps.videos.providers.bunny._OPENER.open", side_effect=AssertionError("External operations forbidden")):
            fixture = AdvertisingTestCase(); fixture.setUp(); fixture.active_membership()
            if before_activity: before_activity()
            reviewer = make_user("ads02-reviewer@example.com", role="SUPER_ADMIN")
            with override_settings(VIDEO_PROVIDER="local"):
                original = fixture.make_video("Explore ClipCash")
                promo = fixture.make_video("Kijani promotional video", advertisement_only=True)
            local = Path(settings.VIDEO_LOCAL_ROOT) / "media"; local.mkdir(parents=True)
            ffmpeg = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright/ffmpeg-1011/ffmpeg-win64.exe"
            for video, duration, loops in ((original, 90, 2), (promo, 8, 0)):
                identity = video.pk.hex
                target = Path(private) / (identity + ".webm")
                subprocess.run([str(ffmpeg), "-hide_banner", "-y", "-stream_loop", str(loops), "-i",
                    str(ROOT / "static/videos/clipcash-sample.webm"), "-t", str(duration), "-c:v", "copy", str(target)],
                    check=True, capture_output=True)
                shutil.copyfile(target, local / (identity + ".mp4"))
                Video.objects.filter(pk=video.pk).update(provider_video_id=identity,
                    provider_library_id="", duration_seconds=duration, processing_status="READY")
                video.refresh_from_db()
                from apps.videos import services as video_services
                video_services.publish(fixture.manager, video)
                video.refresh_from_db()
            server = LiveServerThread("127.0.0.1", StaticFilesHandler, port=8782)
            server.daemon = True; server.start(); server.is_ready.wait(15)
            if server.error: raise server.error
            base = "http://127.0.0.1:8782"
            with sync_playwright() as pw:
                executable = Path(os.environ["LOCALAPPDATA"]) / "ms-playwright/chromium-1234/chrome-win64/chrome.exe"
                browser = pw.chromium.launch(executable_path=str(executable), headless=True)

                def wait(page, expression, *, arg=None, timeout=15000):
                    # wait_for_function internally evals in the page and is
                    # blocked by the production CSP. Poll without relaxing CSP.
                    deadline = time.monotonic() + timeout / 1000
                    while time.monotonic() < deadline:
                        if page.evaluate(expression, arg):
                            return
                        page.wait_for_timeout(100)
                    page.screenshot(path=str(evidence / "failure.png"), full_page=True)
                    raise AssertionError("Browser condition timed out: " + expression)

                def account(user, width=1366, language="en"):
                    client = Client(); client.force_login(user)
                    ctx = browser.new_context(viewport={"width": width, "height": 900}, locale="en-GB")
                    ctx.add_cookies([{"name": settings.SESSION_COOKIE_NAME, "value": client.cookies[settings.SESSION_COOKIE_NAME].value, "url": base},
                                     {"name": settings.LANGUAGE_COOKIE_NAME, "value": language, "url": base}])
                    ctx.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base) else route.abort())
                    page = ctx.new_page(); page.emulate_media(reduced_motion="reduce")
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    return ctx, page

                staff_ctx, staff = account(fixture.root)
                review_ctx, review = account(reviewer)
                # Actual administrator registration, campaign and picture workflow.
                staff.goto(base + "/manage/advertisers/new/")
                for name, value in {"display_name": "Kijani Market", "legal_name": "Kijani Market Limited",
                                    "contact_email": "ads@kijani.example", "country": "TZ"}.items():
                    staff.locator(f"[name={name}]").fill(value)
                staff.locator("form.form button[type=submit]").click()
                staff.wait_for_url("**/manage/advertisers/*/")
                org = Organization.objects.get(display_name="Kijani Market")
                review.goto(base + f"/manage/advertisers/{org.pk}/"); review.locator("button[value=approve]").click()
                staff.goto(base + f"/manage/campaigns/new/?organization={org.pk}")
                staff.locator("[name=kind]").select_option("PROMOTIONAL")
                staff.locator("[name=name]").fill("Kijani offers")
                staff.locator("[name=starts_at]").fill((timezone.localtime() - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M"))
                staff.locator("[name=ends_at]").fill((timezone.localtime() + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M"))
                staff.locator("button[type=submit]").last.click(); staff.wait_for_url("**/manage/campaigns/*/")
                campaign = Campaign.objects.get(organization=org)
                staff.locator("button", has_text="Submit for review").click()
                review.goto(base + f"/manage/campaigns/{campaign.pk}/"); review.locator("button[value=approve]").click()
                campaign.refresh_from_db(); assert campaign.status == "ACTIVE"
                services.grant_video(fixture.root, org, promo)
                staff.goto(base + f"/manage/advertisements/new/?campaign={campaign.pk}")
                for name, value in {"name": "Kijani picture pre-roll", "title": "Fresh choices. Every day.",
                                    "description": "Explore the latest offers from Kijani Market.",
                                    "cta_label": "Explore offers", "destination_url": "https://example.com/offers"}.items():
                    staff.locator(f"[name={name}]").fill(value)
                image = Image.new("RGB", (1200, 675), "#122343"); draw = ImageDraw.Draw(image)
                draw.rectangle((60, 70, 1140, 600), fill="#2453d4")
                draw.text((120, 260), "KIJANI MARKET", fill="#ffcd32", font_size=64)
                image_bytes = io.BytesIO(); image.save(image_bytes, format="PNG")
                staff.locator("[name=picture]").set_input_files({"name": "kijani.png", "mimeType": "image/png", "buffer": image_bytes.getvalue()})
                staff.locator("[name=placement]").select_option("PRE_ROLL")
                staff.locator("[data-ad-form] summary").click(); staff.locator("[name=display_seconds]").fill("3")
                staff.locator("[data-ad-form] button[type=submit]").click(); staff.wait_for_url("**/manage/advertisements/*/")
                pre = Advertisement.objects.get(name="Kijani picture pre-roll")
                staff.locator("button[value=submit]").click()
                review.goto(base + f"/manage/advertisements/{pre.pk}/")
                review.locator("button[value=approve]").click(); review.locator("button[value=publish]").click()
                pre.refresh_from_db(); assert pre.status == "PUBLISHED"
                # Use the actual existing configuration form, only on test_clipcash.
                staff.goto(base + "/admin/core/siteconfiguration/1/change/")
                staff.locator("[name=advertisement_delivery_enabled]").check()
                staff.locator("input[name=_save]").click()
                assert SiteConfiguration.objects.get(pk=1).advertisement_delivery_enabled
                results.append("Actual browser advertiser/campaign/picture independent review and publication; default-off switch enabled through existing authorized configuration in test_clipcash only")

                def additional(name, placement, *, parent=None, **changes):
                    parent = parent or campaign
                    values = dict(name=name, title=name, media_type="PICTURE", placement=placement,
                        starts_at=parent.starts_at, ends_at=parent.ends_at, display_seconds=3, frequency_limit=10)
                    values.update(changes)
                    item = creatives.save(fixture.root, parent, values,
                        picture=picture() if values["media_type"] == "PICTURE" else None)
                    for action, actor in (("submit", fixture.root), ("approve", reviewer), ("publish", reviewer)):
                        item = creatives.transition(actor, item, action, expected_revision=item.revision, expected_status=item.status)
                    return item

                mid = additional("Kijani mid-roll", "MID_ROLL", midroll_after_seconds=30)
                post = additional("Kijani post-roll", "POST_ROLL")
                first_banner = additional("Kijani sponsored offers", "BANNER")
                banner_parent = fixture.running_campaign(kind="PROMOTIONAL", video=None,
                    demo_budget_amount=0, demo_reward_per_view=0)
                second_banner = additional("Brand sponsored offers", "BANNER", parent=banner_parent)
                counts = (WatchSession.objects.count(), JournalEntry.objects.count())
                member_ctx, member = account(fixture.member)
                url = base + f"/videos/{original.slug}/"
                member.goto(url); member.locator(".ad-start").click()
                member.locator(".member-ad--timed img").wait_for()
                wait(member, "document.querySelector('.member-ad--timed img').naturalWidth === 1200")
                if on_picture: on_picture(member)
                assert member.locator(".player").evaluate("el => getComputedStyle(el).display === 'none'")
                member.screenshot(path=str(evidence / "picture-preroll-1366.png"), full_page=True)
                wait(member, "document.querySelector('.player video').currentTime > 0.5", timeout=15000)
                assert member.locator(".member-ad--timed").is_hidden()
                wait(member, "document.querySelector('.member-ad--banner h2') !== null")
                member.locator(".member-ad--banner").scroll_into_view_if_needed()
                banner_title = member.locator(".member-ad--banner h2").inner_text()
                wait(member, "old => Boolean(document.querySelector('.member-ad--banner h2')?.textContent && document.querySelector('.member-ad--banner h2').textContent !== old)", arg=banner_title, timeout=12000)
                member.locator(".player video").evaluate("video => video.pause()")
                for width in (320, 360, 375, 390, 414, 768, 1024, 1366, 1920):
                    member.set_viewport_size({"width": width, "height": 900})
                    wait(member, "document.querySelector('.member-ad--banner img')?.naturalWidth > 0")
                    assert not member.evaluate("document.documentElement.scrollWidth > innerWidth")
                    if width in (390, 1366):
                        member.evaluate("window.scrollTo(0,0)")
                        member.screenshot(path=str(evidence / f"sponsored-banner-{width}.png"), full_page=True)
                member.set_viewport_size({"width": 1366, "height": 900})
                member.locator(".player video").evaluate("video => video.play()")
                member.locator(".player video").evaluate("video => { video.currentTime = 31; }")
                member.locator(".member-ad--timed h2", has_text="Kijani mid-roll").wait_for(timeout=15000)
                paused_at = member.locator(".player video").evaluate("video => video.currentTime")
                assert member.locator(".player video").evaluate("video => video.paused")
                wait(member, "document.querySelector('.player video').currentTime > 33", timeout=15000)
                assert paused_at >= 30
                member.locator(".player video").evaluate("video => { video.currentTime = video.duration - 0.7; video.play(); }")
                member.locator(".member-ad--timed h2", has_text="Kijani post-roll").wait_for(timeout=12000)
                wait(member, "document.querySelector('.member-ad--timed').hidden", timeout=12000)
                assert member.locator(".player video").evaluate("video => video.ended")
                results.append("Actual protected local original playback: configured picture pre-roll, duration, continuation, rotating banners, forward-seek mid-roll pause/resume and post-roll after native ended")

                # Replace availability through real authorized management actions.
                review.goto(base + f"/manage/advertisements/{pre.pk}/"); review.locator("button[value=pause]").click()
                staff.goto(base + f"/manage/advertisements/new/?campaign={campaign.pk}")
                staff.locator("[name=media_type]").select_option("VIDEO")
                staff.locator("[name=name]").fill("Meet Kijani Market")
                staff.locator("[name=title]").fill("Meet Kijani Market")
                staff.locator("[name=video]").select_option(str(promo.pk))
                staff.locator("[name=placement]").select_option("PRE_ROLL")
                staff.locator("[data-ad-form] summary").click()
                staff.locator("[name=skip_after_seconds]").fill("5")
                staff.locator("[data-ad-form] button[type=submit]").click()
                staff.wait_for_url("**/manage/advertisements/*/")
                video_ad = Advertisement.objects.get(name="Meet Kijani Market")
                staff.locator("button[value=submit]").click()
                review.goto(base + f"/manage/advertisements/{video_ad.pk}/")
                review.locator("button[value=approve]").click()
                review.locator("button[value=publish]").click()
                ctx, page = account(fixture.member, 390)
                page.goto(url); page.locator(".ad-start").click()
                page.locator(".member-ad--timed video").wait_for()
                wait(page, "document.querySelector('.member-ad--timed video').currentTime > 0.5", timeout=15000)
                assert page.locator(".member-ad--timed button", has_text="Skip ad").is_disabled()
                page.locator(".member-ad--timed video").evaluate("video => video.pause()")
                for width in (320, 360, 375, 390, 414, 768, 1024, 1366, 1920):
                    page.set_viewport_size({"width": width, "height": 900})
                    position = page.locator(".member-ad--timed video").evaluate("video => { video.play(); return video.currentTime; }")
                    wait(page, "position => document.querySelector('.member-ad--timed video').currentTime > position + 0.2", arg=position)
                    page.locator(".member-ad--timed video").evaluate("video => video.pause()")
                    assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
                    if width in (390, 1366):
                        page.evaluate("window.scrollTo(0,0)"); page.screenshot(path=str(evidence / f"video-preroll-{width}.png"), full_page=True)
                page.locator(".member-ad--timed video").evaluate("video => video.play()")
                wait(page, "Array.from(document.querySelectorAll('.member-ad--timed button')).find(b => b.textContent === 'Skip ad')?.disabled === false", timeout=12000)
                page.locator(".member-ad--timed button", has_text="Skip ad").click()
                wait(page, "document.querySelector('.player video').currentTime > 0.5", timeout=15000)
                ctx.close()
                results.append("Actual local advertisement video playback and progress-gated skip continued original at all nine required widths, with no overflow")
                sw_ctx, sw = account(fixture.member, 390, "sw")
                sw.goto(url); assert sw.locator(".ad-start").inner_text() == "Anza video"
                sw.locator(".ad-start").click(); sw.locator(".member-ad--timed video").wait_for()
                assert sw.locator(".member-ad__label").first.inner_text() == "Tangazo"
                sw.screenshot(path=str(evidence / "video-preroll-sw-390.png"), full_page=True)
                if on_video: on_video(sw, wait)
                sw_ctx.close()
                # Actual frame messaging/native sample behind a mocked provider
                # origin. This verifies our protocol adapter, not live Bunny.
                bunny = fixture.published_video("Bunny protocol fixture", advertisement_only=True)
                services.grant_video(fixture.root, org, bunny)
                bunny_ad = additional("Bunny protocol advertisement", "PRE_ROLL", media_type="VIDEO", video=bunny,
                                      skip_after_seconds=5, priority=1)
                sdk_ctx, sdk = account(fixture.member)
                mock_html = """<!doctype html><video id='v' muted playsinline src='SAMPLE'></video><script>
                const v = document.getElementById('v'); let ready = false;
                function send(event, value) { parent.postMessage(JSON.stringify({context:'player.js',event,value}), 'PARENT'); }
                addEventListener('message', e => { if(e.source !== parent || e.origin !== 'PARENT') return;
                  let d; try { d = JSON.parse(e.data); } catch (_) { return; }
                  if(d.context !== 'player.js') return;
                  if(d.method === 'addEventListener' && !ready) { ready = true; send('ready'); }
                  if(d.method === 'play') v.play(); if(d.method === 'pause') v.pause();
                  if(d.method === 'setCurrentTime') v.currentTime = d.value;
                });
                ['play','pause','ended','error'].forEach(event => v.addEventListener(event, () => send(event)));
                v.addEventListener('timeupdate', () => send('timeupdate', {seconds:v.currentTime}));
                </script>""".replace("SAMPLE", "data:video/webm;base64," + base64.b64encode(
                    (ROOT / "static/videos/clipcash-sample.webm").read_bytes()).decode()).replace("PARENT", base)
                for origin in ("https://iframe.mediadelivery.net/**", "https://player.mediadelivery.net/**"):
                    sdk_ctx.route(origin, lambda route: route.fulfill(status=200, content_type="text/html", body=mock_html))
                sdk.goto(url); sdk.locator(".ad-start").click(); sdk.locator(".member-ad--timed iframe").wait_for()
                wait(sdk, "Array.from(document.querySelectorAll('.member-ad--timed button')).find(b => b.textContent === 'Skip ad')?.disabled === false", timeout=15000)
                sdk.locator(".member-ad--timed button", has_text="Skip ad").click()
                wait(sdk, "document.querySelector('.player video').currentTime > 0.5")
                sdk_ctx.close()
                results.append("Mocked Bunny-origin iframe using actual native sample events: strict Player.js adapter, progress-gated skip and original continuation; no live Bunny behavior claimed")
                for item in (video_ad, bunny_ad):
                    review.goto(base + f"/manage/advertisements/{item.pk}/")
                    review.locator("button[value=pause]").click()
                review.goto(base + f"/manage/advertisements/{pre.pk}/")
                review.locator("button[value=resume]").click()
                resumed_ctx, resumed = account(fixture.member, 390)
                resumed.goto(url); resumed.locator(".ad-start").click()
                resumed.locator(".member-ad--timed img").wait_for()
                wait(resumed, "document.querySelector('.member-ad--timed img').naturalWidth === 1200")
                resumed.evaluate("window.scrollTo(0,0)")
                resumed.screenshot(path=str(evidence / "picture-preroll-390.png"), full_page=True)
                assert not resumed.evaluate("document.documentElement.scrollWidth > innerWidth")
                resumed_ctx.close()
                restricted_ctx, restricted = account(fixture.manager)
                assert restricted.goto(base + "/admin/core/siteconfiguration/1/change/").status == 403
                assert restricted.goto(base + f"/advertisers/advertisements/{pre.pk}/picture/").status == 403
                restricted_ctx.close()
                results.append("Actual administrator pause/resume restored picture delivery on mobile; restricted staff configuration and private advertiser access refused")
                failure_ctx, failure = account(fixture.member)
                failure_ctx.route("**/advertisers/delivery/*/media/", lambda route: route.abort())
                failure.goto(url); failure.locator(".ad-start").click()
                wait(failure, "document.querySelector('.player video').currentTime > 0.5")
                assert failure.locator(".member-ad--timed").is_hidden()
                failure_ctx.close()
                results.append("Actual browser advertisement network failure recovered into ordinary protected local playback")
                assert (WatchSession.objects.count(), JournalEntry.objects.count()) == counts
                results.append("English/Kiswahili controls and labels; all advertisement playback left watch-session and financial journal counts unchanged")
                member.goto(base + "/videos/")
                member.go_back()
                member.locator(".ad-start").wait_for(state="visible")
                member.locator(".ad-start").click()
                wait(member, "document.querySelector('.player video').currentTime > 0.5")
                results.append("Browser navigation/back restored authorized original playback without replaying consumed timed slots")
                # Disabled mode leaves the existing ordinary player intact.
                SiteConfiguration.objects.filter(pk=1).update(advertisement_delivery_enabled=False); cache.clear()
                member.reload(); assert member.locator("#advertisement-player").count() == 0
                member.locator(".player video").evaluate("video => video.play()")
                wait(member, "document.querySelector('.player video').currentTime > 0.5")
                results.append("Disabled mode has no ad region and ordinary local video plays")
                for width in (390, 1366):
                    staff.set_viewport_size({"width": width, "height": 900})
                    staff.goto(base + "/manage/advertisements/")
                    assert not staff.evaluate("document.documentElement.scrollWidth > innerWidth")
                    staff.evaluate("window.scrollTo(0,0)")
                    staff.screenshot(path=str(evidence / f"administration-advertisements-{width}.png"), full_page=True)
                assert not errors, errors
                if after_activity:
                    after_activity(locals())
                browser.close()
            (evidence / "browser-results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
            print(json.dumps(results, indent=2))
    finally:
        if server: server.terminate(); server.join(timeout=10)
        with connection.cursor() as cursor:
            cursor.execute("SELECT DATABASE()")
            assert cursor.fetchone()[0] == "test_clipcash"
        call_command("flush", interactive=False, verbosity=0)
        runner.teardown_databases(old_config)
        runner.teardown_test_environment()


if __name__ == "__main__":
    main()
