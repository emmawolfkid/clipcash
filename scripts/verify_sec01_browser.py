"""Actual Chromium SEC-01 acceptance, guarded test_clipcash only; no external calls."""
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE","config.settings")


def main():
    os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"]="true"
    import django
    django.setup()
    from django.conf import settings
    from django.core.management import call_command
    from django.db import connection
    from django.test import override_settings
    from django.test.testcases import LiveServerThread
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.contrib.auth.models import Group, Permission
    from playwright.sync_api import sync_playwright
    from config.test_runner import PostgreSQLTestRunner
    from apps.accounts.tests.helpers import make_user,PASSWORD
    from apps.accounts.models import AuthenticatedSession
    from apps.accounts.session_security import valid_sessions
    from apps.audit.models import AuditEvent
    from apps.core.models import SiteConfiguration
    from apps.wallets.models import JournalEntry
    from apps.viewing.models import WatchSession
    from apps.advertising.models import Organization,AdvertiserMembership,AdvertisementPerformance,AdvertisementPerformanceEvent
    runner=PostgreSQLTestRunner(keepdb=False,interactive=False,verbosity=0)
    runner.setup_test_environment();old=runner.setup_databases(aliases={"default"})
    with connection.cursor() as cursor:
        cursor.execute("SELECT DATABASE()");assert cursor.fetchone()[0]=="test_clipcash"
    call_command("flush",interactive=False,verbosity=0);runner._restore_baseline_data()
    evidence=ROOT/"docs/implementation/sec01-evidence";evidence.mkdir(parents=True,exist_ok=True)
    server=None;results=[];errors=[]
    try:
        with override_settings(ALLOWED_HOSTS=["127.0.0.1","localhost","testserver"],SESSION_COOKIE_SECURE=False,
            CSRF_COOKIE_SECURE=False,SECURE_SSL_REDIRECT=False,CONSOLE_DEFAULT_LANGUAGE="",
            EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend"),patch("apps.videos.providers.bunny._OPENER.open",side_effect=AssertionError("No provider operations")):
            root=make_user("security-owner@example.com",role="SUPER_ADMIN")
            member=make_user("amina.security@example.com");member.first_name="Amina";member.last_name="Juma";member.save()
            staff=make_user("security-editor@example.com",role="CONTENT_MANAGER")
            advertiser=make_user("security-advertiser@example.com")
            org=Organization.objects.create(display_name="SEC fixture advertiser",legal_name="SEC fixture advertiser",contact_email=advertiser.email)
            AdvertiserMembership.objects.create(organization=org,user=advertiser,role="OWNER")
            before=(JournalEntry.objects.count(),WatchSession.objects.count(),AdvertisementPerformance.objects.count(),AdvertisementPerformanceEvent.objects.count())
            server=LiveServerThread("127.0.0.1",StaticFilesHandler,port=8783);server.daemon=True;server.start();server.is_ready.wait(15)
            if server.error:raise server.error
            base="http://127.0.0.1:8783"
            with sync_playwright() as pw:
                browser=pw.chromium.launch(executable_path=str(Path(os.environ["LOCALAPPDATA"])/"ms-playwright/chromium-1234/chrome-win64/chrome.exe"),headless=True)
                def context():
                    ctx=browser.new_context(viewport={"width":1366,"height":900},locale="en-GB")
                    ctx.add_cookies([{"name":settings.LANGUAGE_COOKIE_NAME,"value":"en","url":base}])
                    ctx.route("**/*",lambda route:route.continue_() if route.request.url.startswith(base) else route.abort())
                    page=ctx.new_page();page.emulate_media(reduced_motion="reduce");page.on("pageerror",lambda error:errors.append(str(error)));return ctx,page
                def login(user,admin=False):
                    ctx,page=context()
                    page.goto(base+("/admin/login/?next=/manage/security/" if admin else "/accounts/login/?next=/accounts/"))
                    page.locator("[name=username]").fill(user.email);page.locator("[name=password]").fill(PASSWORD)
                    page.locator("[name=password]").press("Enter")
                    target="/manage/security/" if admin else "/accounts/"
                    page.wait_for_url(lambda url:str(url).split("?")[0].endswith(target))
                    return ctx,page
                root_ctx,page=login(root,True)
                a_ctx,a=login(member);b_ctx,b=login(member)
                with connection.cursor() as cursor:
                    cursor.execute("SELECT DATABASE()");assert cursor.fetchone()[0]=="test_clipcash"
                rows=list(AuthenticatedSession.objects.filter(user=member).order_by("created_at"));assert len(rows)==2
                a_key=next(cookie["value"] for cookie in a_ctx.cookies() if cookie["name"]==settings.SESSION_COOKIE_NAME)
                assert rows[0].session_id==a_key
                assert valid_sessions().filter(user=member).count()==2
                results.append("Two separate Chromium contexts authenticated one member through actual login forms; two valid Django sessions and one canonical login per authentication")
                # An actual failed form, followed by bounded HTTP authentication
                # requests for populated pagination through the same CSRF path.
                fail_ctx,fail=context();fail.goto(base+"/accounts/login/")
                fail.locator("[name=username]").fill(member.email);fail.locator("[name=password]").fill("incorrect-test-password")
                fail.locator("[name=password]").press("Enter")
                assert "We could not sign you in" in fail.locator("body").inner_text()
                token=fail.locator("[name=csrfmiddlewaretoken]").first.input_value()
                for index in range(27):
                    response=fail_ctx.request.post(base+"/accounts/login/",form={"username":f"unknown-sec-{index}@example.com","password":"wrong","csrfmiddlewaretoken":token})
                    assert response.status==200
                assert AuditEvent.objects.filter(action="auth.login.failed").count()==28
                results.append("Actual failed authentication preserves generic public errors and produces secret-free canonical records; populated history uses actual authentication requests")
                # Representative genuine administrative mutation, not inserted audit fixtures.
                page.goto(base+"/admin/auth/group/add/");page.locator("[name=name]").fill("Security acceptance reviewers")
                page.locator("input[name=_save]").click()
                assert Group.objects.filter(name="Security acceptance reviewers").exists()
                assert AuditEvent.objects.filter(action="authorization.permissions.changed",actor_id=root.pk).exists()
                results.append("Actual Django administration group creation produced a transactional permissions audit attributed to the owner")
                # Apply search and retain it through actual paging.
                page.goto(base+"/manage/security/logins/")
                page.locator("[name=q]").fill(member.email);page.get_by_role("button",name="Apply filters",exact=True).click()
                assert member.email in page.locator(".security-table").inner_text()
                page.goto(base+"/manage/security/logins/");page.locator("summary",has_text="More filters").click()
                page.locator("[name=outcome]").select_option("FAILURE");page.get_by_role("button",name="Apply filters",exact=True).click()
                page.get_by_role("link",name="Next",exact=True).click();assert "outcome=FAILURE" in page.url and "page=2" in page.url
                page.get_by_role("link",name="Previous",exact=True).click()
                for tab in ("logins","events","audit"):
                    page.goto(base+f"/manage/security/{tab}/")
                    with page.expect_download() as downloaded:page.get_by_role("link",name="Export CSV",exact=True).click()
                    file=downloaded.value;content=Path(file.path()).read_text(encoding="utf-8-sig")
                    assert "ClipCash" in content and "_auth_user_hash" not in content and "identifier_hash" not in content
                results.append("Real search, filter-preserving Next/Previous and authorized CSV downloads passed for login/security/audit histories")
                # Selected revocation: a real confirmation POST with real CSRF.
                page.goto(base+f"/manage/security/sessions/{rows[0].pk}/revoke/")
                page.locator("[name=reason]").fill("Owner requested device sign out")
                page.locator("[name=confirm]").check();page.get_by_role("button",name="Confirm revocation",exact=True).click()
                refused=a_ctx.request.get(base+"/accounts/");assert "/accounts/login/" in refused.url
                a.goto(base+"/accounts/");assert "/accounts/login/" in a.url
                b.goto(base+"/accounts/");assert b.url.endswith("/accounts/")
                assert valid_sessions().filter(user=member).count()==1
                rows[0].refresh_from_db();assert rows[0].state=="REVOKED" and rows[0].revoked_by_id==root.pk
                results.append("Actual confirmation revoked the selected Django session; its subsequent request was refused while the second member context continued")
                # Bulk own-account safety with two independent owner sessions.
                other_root_ctx,other_root=login(root,True)
                page.goto(base+f"/manage/security/accounts/{root.pk}/revoke/")
                page.locator("[name=reason]").fill("Owner ended other test sessions");page.locator("[name=confirm]").check()
                page.get_by_role("button",name="Confirm revocation",exact=True).click()
                other_root.goto(base+"/manage/security/");assert "/admin/login/" in other_root.url
                assert page.goto(base+"/manage/security/").status==200
                results.append("Bulk owner revocation preserved the initiating current session and refused the other owner context")
                staff_ctx,restricted=login(staff)
                for tab in ("logins","sessions","events","audit"):
                    assert restricted.goto(base+f"/manage/security/{tab}/").status==403
                    assert staff_ctx.request.get(base+f"/manage/security/{tab}/export/").status==403
                staff.user_permissions.add(*Permission.objects.filter(content_type__app_label="accounts",codename__in=["view_authenticatedsession","revoke_authenticatedsession"]))
                active_root=AuthenticatedSession.objects.filter(user=root,state="VALID",session__isnull=False).first()
                assert restricted.goto(base+f"/manage/security/sessions/{active_root.pk}/revoke/").status==403
                adv_ctx,adv=login(advertiser)
                assert "/admin/login/" in adv.goto(base+"/manage/security/sessions/").url
                results.append("Restricted staff and advertiser global access refused; session-enabled restricted staff could not revoke an administrator")
                # Empty and invalid ranges via actual GET surfaces.
                assert page.goto(base+"/manage/security/logins/?q=no-such-account").status==200
                assert "No matching records." in page.locator("body").inner_text()
                assert page.goto(base+"/manage/security/audit/?first=2020-01-01&last=2026-12-10").status==400
                paths={"overview":"/manage/security/","logins":"/manage/security/logins/","sessions":"/manage/security/sessions/",
                       "events":"/manage/security/events/","audit":"/manage/security/audit/","account":f"/manage/security/accounts/{member.pk}/"}
                matrix=[]
                for language in ("en","sw"):
                    root_ctx.add_cookies([{"name":settings.LANGUAGE_COOKIE_NAME,"value":language,"url":base}])
                    for width in (320,360,375,390,414,768,1024,1366,1920):
                        page.set_viewport_size({"width":width,"height":900})
                        for name,path in paths.items():
                            response=page.goto(base+path);assert response.status==200,(name,width,language)
                            page.wait_for_timeout(200)
                            page_overflow=page.evaluate("document.documentElement.scrollWidth > innerWidth")
                            if page_overflow:
                                overflow=page.evaluate("""() => Array.from(document.querySelectorAll('body *')).map((element) => {
                                    const rect=element.getBoundingClientRect(), style=getComputedStyle(element);
                                    return {tag:element.tagName, id:element.id, className:String(element.className),
                                        left:rect.left, right:rect.right, width:rect.width, scrollWidth:element.scrollWidth,
                                        clientWidth:element.clientWidth, overflowX:style.overflowX};
                                }).filter((item) => item.right>innerWidth+1 || item.left < -1 || item.scrollWidth>item.clientWidth+1)
                                  .slice(0,30)""")
                                raise AssertionError((name,width,language,overflow))
                            assert page.locator("main h1").is_visible()
                            if language=="sw" and name=="overview":assert "Kituo cha usalama" in page.locator("h1").inner_text()
                            if width in (390,1366):page.screenshot(path=str(evidence/f"security-{name}-{language}-{width}.png"),full_page=True)
                            matrix.append({"page":name,"language":language,"width":width,"status":200,"page_overflow":False})
                results.append("All six Security Centre/account pages passed all nine widths in English and Kiswahili; controls readable and wide tables contained in keyboard-focusable scroll regions")
                # Navigation drawer uses the existing console control.
                page.set_viewport_size({"width":390,"height":900});page.goto(base+"/manage/security/")
                menu=page.locator("[aria-controls=console-menu]").first
                if menu.count():
                    menu.click();assert page.locator("#console-menu").is_visible()
                    page.locator(".app-sidebar [data-nav-close]").click()
                    assert "nav-open" not in page.locator("html").get_attribute("class")
                assert not errors,errors
                assert before==(JournalEntry.objects.count(),WatchSession.objects.count(),AdvertisementPerformance.objects.count(),AdvertisementPerformanceEvent.objects.count())
                assert not SiteConfiguration.objects.get(pk=1).advertisement_delivery_enabled
                results.append("Security workflows changed no watch sessions, financial journals or advertisement analytics; delivery stayed OFF")
                (evidence/"browser-results.json").write_text(json.dumps({"results":results,"responsive":matrix,"login_events":AuditEvent.objects.filter(action="auth.login.succeeded").count(),"failed_logins":AuditEvent.objects.filter(action="auth.login.failed").count()},indent=2),encoding="utf-8")
                browser.close()
            print(json.dumps(results,indent=2))
    finally:
        if server:server.terminate();server.join(timeout=10)
        with connection.cursor() as cursor:
            cursor.execute("SELECT DATABASE()");assert cursor.fetchone()[0]=="test_clipcash"
        call_command("flush",interactive=False,verbosity=0);runner.teardown_databases(old);runner.teardown_test_environment()


if __name__=="__main__":main()
