"""Render real Django pages against the guarded test database only. Run after other tests."""
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


def main():
    # Playwright owns an event loop; all ORM work below targets the guarded disposable DB.
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"
    import django
    django.setup()
    from django.conf import settings
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.db import connection
    from django.test import Client, override_settings
    from django.test.testcases import LiveServerThread
    from django.urls import reverse
    from PIL import Image
    from playwright.sync_api import sync_playwright
    from config.test_runner import PostgreSQLTestRunner
    from apps.videos.tests.helpers import VideoTestCase, make_user
    from apps.videos.models import Video
    from apps.videos import services
    from apps.payments import manual
    from apps.memberships.services import ensure_activation_pending
    from apps.payments.tests.manual_helpers import MANUAL_ON

    evidence = ROOT / "docs/implementation/sim05b-evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    runner = PostgreSQLTestRunner(keepdb=True, interactive=False, verbosity=0)
    runner.setup_test_environment()
    old = runner.setup_databases(aliases={"default"})
    with connection.cursor() as cursor:
        cursor.execute("SELECT DATABASE()" if connection.vendor == "mysql" else "SELECT current_database()")
        assert cursor.fetchone()[0].startswith("test_")
    call_command("flush", interactive=False, verbosity=0)
    runner._restore_baseline_data()
    server = None
    results = []
    try:
        with tempfile.TemporaryDirectory() as folder, MANUAL_ON, override_settings(
            VIDEO_PROVIDER="local", VIDEO_LOCAL_ROOT=folder, ALLOWED_HOSTS=["127.0.0.1", "localhost", "testserver"],
            SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False, SECURE_SSL_REDIRECT=False,
            EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        ):
            fixture = VideoTestCase(); fixture.setUp()
            fixture.active_membership()
            from apps.wallets import wallet_services
            wallet_services.ensure_wallet(fixture.member)
            manual.publish_instruction(fixture.root, provider_label="Airtel Money", business_number="123456",
                                       recipient_name="CLIPCASH TEST RECIPIENT", activation_fee=2500)
            inactive = make_user("sim05b-inactive@example.com")
            unpaid = ensure_activation_pending(inactive)
            pending = make_user("sim05b-pending@example.com")
            subscription = ensure_activation_pending(pending)
            claim, _ = manual.submit_claim(pending, subscription, payer_name="Wakala Test",
                                            payer_phone="0781234567")
            video = fixture.make_video("Video ya majaribio", description="Maelezo ya video kutoka kwenye hifadhidata.")
            thumbnail = "a" * 32 + ".png"
            path = Path(folder) / "thumbnails"; path.mkdir()
            Image.new("RGB", (480, 270), "#234971").save(path / thumbnail)
            Video.objects.filter(pk=video.pk).update(provider_video_id="a" * 32, thumbnail_file=thumbnail,
                                                    processing_status="READY", duration_seconds=65)
            video.refresh_from_db(); services.publish(fixture.manager, video)
            server = LiveServerThread("127.0.0.1", StaticFilesHandler, port=8785)
            server.daemon = True; server.start(); server.is_ready.wait(15)
            if server.error: raise server.error
            base = "http://127.0.0.1:8785"
            scenarios = [("public", None, "/"), ("registration", None, reverse("accounts:register")),
                         ("login", None, reverse("accounts:login")),
                         ("activation", inactive, reverse("payments:manual_pay", args=[unpaid.pk])),
                         ("pending", pending, reverse("payments:manual_claim", args=[claim.pk])),
                         ("videos", fixture.member, reverse("videos:library")),
                         ("home", fixture.member, reverse("dashboard")),
                         ("transactions", fixture.member, reverse("transactions")),
                         ("withdrawals", fixture.member, reverse("withdrawals:overview")),
                         ("account", fixture.member, reverse("accounts:profile"))]
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                for width in (320, 360, 390, 430, 768, 1366):
                    for name, user, url in scenarios:
                        context = browser.new_context(viewport={"width": width, "height": 900})
                        cookies = [{"name": settings.LANGUAGE_COOKIE_NAME, "value": "sw", "url": base}]
                        if user:
                            client = Client(); client.force_login(user)
                            cookies.append({"name": settings.SESSION_COOKIE_NAME,
                                            "value": client.cookies[settings.SESSION_COOKIE_NAME].value, "url": base})
                        context.add_cookies(cookies)
                        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base) else route.abort())
                        page = context.new_page()
                        response = page.goto(base + url, wait_until="networkidle")
                        page.screenshot(path=str(evidence / f"{name}-{width}.png"), full_page=True)
                        metrics = page.evaluate("""() => ({width:innerWidth, scroll:document.documentElement.scrollWidth,
                            header:getComputedStyle(document.querySelector('header') || document.body).backgroundColor,
                            brokenImages:[...document.images].filter(img => !img.complete || !img.naturalWidth).length,
                            button:document.querySelector('.button') ? getComputedStyle(document.querySelector('.button')).backgroundColor : null})""")
                        row = {"page": name, "width": width, "status": response.status, **metrics}
                        row["passed"] = response.status == 200 and metrics["scroll"] <= width and metrics["brokenImages"] == 0
                        results.append(row)
                        context.close()
                browser.close()
            (evidence / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
            print(json.dumps({"screenshots": len(results), "failures": [r for r in results if not r["passed"]]}))
            return 0 if all(r["passed"] for r in results) else 1
    finally:
        if server: server.terminate(); server.join(10)
        runner.teardown_databases(old)
        runner.teardown_test_environment()


if __name__ == "__main__":
    sys.exit(main())
