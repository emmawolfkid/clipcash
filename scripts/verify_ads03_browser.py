"""ADS-01/02 actual workflow plus durable analytics acceptance in test_clipcash.

Reuses ADS-02's isolated real-media/provider-mocked harness. No aggregate fixture
is inserted: reported metrics are compared with events from actual member UI.
"""
import json
from pathlib import Path
import sys
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT / "scripts"))
from verify_ads02_browser import main


def coverage():
    from django.utils import timezone
    from apps.advertising.models import AdvertisementAnalyticsCoverage
    AdvertisementAnalyticsCoverage.objects.get_or_create(pk=1,defaults={"started_at":timezone.now()})


def deliberate_click(page):
    with page.expect_popup() as popup:
        page.locator(".member-ad--timed a").click()
    popup.value.close()  # The harness blocks external destinations; no real fetch.


def natural_completion(page, wait):
    wait(page, "document.querySelector('.member-ad--timed').hidden && document.querySelector('.player video').currentTime > 0.5", timeout=20000)


def reporting(state):
    from django.conf import settings
    from django.utils import timezone
    from apps.advertising.models import AdvertisementPerformance as Fact, AdvertisementPerformanceEvent as Event
    from apps.advertising import performance
    from apps.reports import services as reports
    from apps.advertising import creatives
    page, base, account, wait = (state[key] for key in ("staff","base","account","wait"))
    evidence, fixture, results = (state[key] for key in ("evidence","fixture","results"))
    assert not state["org"].memberships.exists(), "Staff-managed advertiser must not require a login"
    state["additional"]("Video mid-roll acceptance","MID_ROLL",media_type="VIDEO",video=state["promo"],
                        midroll_after_seconds=30,priority=1)
    state["additional"]("Video post-roll acceptance","POST_ROLL",media_type="VIDEO",video=state["promo"],priority=1)
    # A second actual eligible account proves distinct audience ingestion rather
    # than supplying a synthetic aggregate or changing an audience pseudonym.
    from apps.accounts.tests.helpers import make_user
    from apps.wallets.models import JournalEntry
    from apps.viewing.models import WatchSession
    second=make_user("ads03-second-member@example.com")
    fixture.active_membership(member=second)
    before=(JournalEntry.objects.count(),WatchSession.objects.count())
    page.goto(base+"/admin/core/siteconfiguration/1/change/")
    page.locator("[name=advertisement_delivery_enabled]").check(); page.locator("input[name=_save]").click()
    second_ctx, second_page=account(second)
    from django.db import DatabaseError
    stored=(Fact.objects.count(),Event.objects.count())
    with patch("apps.advertising.performance_events.record",side_effect=DatabaseError("fixture persistence outage")):
        second_page.goto(base+f"/videos/{state['original'].slug}/"); second_page.locator(".ad-start").click()
        wait(second_page,"document.querySelector('.player video').currentTime > 0.5")
    assert (Fact.objects.count(),Event.objects.count())==stored
    second_page.reload(); second_page.locator(".ad-start").click()
    second_page.locator(".member-ad--timed img").wait_for()
    wait(second_page,"document.querySelector('.player video').currentTime > 0.5")
    second_page.locator(".player video").evaluate("v => {v.currentTime=31;v.play();}")
    second_page.locator(".member-ad--timed h2",has_text="Video mid-roll acceptance").wait_for()
    wait(second_page,"document.querySelector('.member-ad--timed video').currentTime > 0.5")
    assert second_page.locator(".player video").evaluate("v=>v.paused")
    wait(second_page,"document.querySelector('.member-ad--timed').hidden && document.querySelector('.player video').currentTime > 33",timeout=20000)
    second_page.locator(".player video").evaluate("v=>{v.currentTime=v.duration-0.7;v.play();}")
    second_page.locator(".member-ad--timed h2",has_text="Video post-roll acceptance").wait_for()
    wait(second_page,"document.querySelector('.member-ad--timed video').currentTime > 0.5")
    wait(second_page,"document.querySelector('.member-ad--timed').hidden",timeout=20000)
    assert second_page.locator(".player video").evaluate("v=>v.ended")
    second_ctx.close()
    page.goto(base+"/admin/core/siteconfiguration/1/change/")
    page.locator("[name=advertisement_delivery_enabled]").uncheck(); page.locator("input[name=_save]").click()
    assert (JournalEntry.objects.count(),WatchSession.objects.count())==before
    expected_impressions=Event.objects.filter(kind="presented").count()
    expected_clicks=Event.objects.filter(kind="click",performance__presented_at__isnull=False).count()
    assert expected_impressions > 0 and expected_clicks > 0
    assert Event.objects.filter(kind="completed",performance__media_type="VIDEO").exists()
    assert Fact.objects.filter(presented_at__isnull=False).values("audience_key").distinct().count()==2
    url=base+"/manage/advertising-performance/"
    page.goto(url)
    def card(label): return page.locator(".performance-card").filter(has=page.get_by_role("heading",name=label,exact=True)).locator("p").inner_text()
    assert int(card("Impressions"))==expected_impressions
    assert int(card("Clicks"))==expected_clicks
    assert int(card("Video starts"))==Event.objects.filter(kind="started").count()
    assert int(card("Video completions"))==Event.objects.filter(kind="completed",performance__media_type="VIDEO").count()
    assert int(card("Skips"))==Event.objects.filter(kind="skipped").count()
    assert int(card("Delivery failures"))==Event.objects.filter(kind="failed").count()
    assert int(card("Unique members reached"))==Fact.objects.filter(presented_at__isnull=False).values("audience_key").distinct().count()
    for width in (320,360,375,390,414,768,1024,1366,1920):
        page.set_viewport_size({"width":width,"height":900})
        page.goto(url)
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        assert page.locator("button[type=submit]",has_text="Apply filters").is_visible()
        if width in (390,1366):
            page.evaluate("window.scrollTo(0,0)"); page.screenshot(path=str(evidence/f"performance-admin-{width}.png"),full_page=True)
    # Real GET form submission and consistent detail scope.
    page.locator("[name=advertiser]").select_option(str(state["org"].pk))
    page.locator("button[type=submit]",has_text="Apply filters").click()
    assert page.url.find("advertiser=")>0
    page.goto(url+f"?campaign={state['campaign'].pk}")
    assert page.locator(".performance-panel",has_text=state["campaign"].name).count()>0
    from django.core.paginator import Paginator as DjangoPaginator
    with patch("apps.advertising.performance.Paginator",side_effect=lambda rows,size: DjangoPaginator(rows,2)):
        page.goto(url+f"?campaign={state['campaign'].pk}&period=30")
        page.get_by_role("link",name="Next",exact=True).click()
        assert "page=2" in page.url and str(state["campaign"].pk) in page.url
        page.get_by_role("link",name="Previous",exact=True).click()
        assert "page=1" in page.url
    page.goto(url+f"?advertisement={state['pre'].pk}")
    assert page.locator(".performance-panel",has_text="not applicable to picture").count()>0
    with page.expect_download() as download:
        page.get_by_role("link",name="Export performance report",exact=True).click()
    content=Path(download.value.path()).read_text(encoding="utf-8-sig")
    assert "Kijani Market" in content and "Configured offer" not in content
    for fact in Fact.objects.all(): assert fact.audience_key not in content
    # Own-organization data: Brand has real banner presentations from this run.
    advertiser_ctx, advertiser=account(fixture.owner)
    own=base+f"/advertisers/{fixture.org.pk}/performance/"
    for width in (320,360,375,390,414,768,1024,1366,1920):
        advertiser.set_viewport_size({"width":width,"height":900}); advertiser.goto(own)
        assert not advertiser.evaluate("document.documentElement.scrollWidth > innerWidth")
        assert advertiser.get_by_role("heading",name="Advertisement performance",exact=True).is_visible()
        assert "Kijani picture pre-roll" not in advertiser.locator("body").inner_text()
        if width in (390,1366): advertiser.screenshot(path=str(evidence/f"performance-advertiser-{width}.png"),full_page=True)
    with advertiser.expect_download() as own_download:
        advertiser.get_by_role("link",name="Export performance report",exact=True).click()
    own_csv=Path(own_download.value.path()).read_text(encoding="utf-8-sig")
    assert "Brand" in own_csv and "Kijani" not in own_csv
    assert advertiser.goto(base+f"/advertisers/{state['org'].pk}/performance/").status==404
    assert advertiser.goto(base+f"/advertisers/{state['org'].pk}/performance/export/").status==404
    restricted_ctx, restricted=account(fixture.manager)
    assert restricted.goto(url).status==403
    assert restricted.goto(url+"export/").status==403
    restricted_ctx.close()
    # Filters, empty and invalid states, no manual event or aggregate insertion.
    page.goto(url+"?period=yesterday"); assert page.get_by_text("No recorded advertisement activity matches these filters.",exact=True).count()>0
    assert page.goto(url+"?period=custom&first=2020-01-01&last=2026-12-01").status==400
    for language, title in (("sw","Matokeo ya matangazo"),("en","Advertisement performance")):
        state["staff_ctx"].add_cookies([{"name":settings.LANGUAGE_COOKIE_NAME,"value":language,"url":base}])
        for width in (390,1366):
            page.set_viewport_size({"width":width,"height":900}); page.goto(url)
            assert page.get_by_role("heading",name=title,exact=True).is_visible()
            assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
            if language=="sw": page.screenshot(path=str(evidence/f"performance-sw-{width}.png"),full_page=True)
    # Archiving preserves accepted presentation and click history.
    item=state["pre"]; item.refresh_from_db(); review=state["review"]
    review.goto(base+f"/manage/advertisements/{item.pk}/")
    for action in ("end","archive"):
        review.locator("[name=confirm]").check()
        review.locator(f"button[value={action}]").click()
    item.refresh_from_db(); assert item.status=="ARCHIVED"
    page.goto(url+f"?advertisement={item.pk}")
    assert int(card("Impressions"))==Fact.objects.filter(advertisement_id=item.pk,presented_at__isnull=False).count()
    assert "Archived" in page.locator("body").inner_text()
    advertiser_ctx.close()
    results.append(f"Durable analytics matched actual member activity: {expected_impressions} qualifying presentations and {expected_clicks} unique clicked deliveries; no aggregate fixtures")
    results.append("Admin and own-organization reporting passed all nine widths; English/Kiswahili, real filter submission, CSV download, empty/invalid states, isolation, permissions and archived history passed")
    results.append("Actual local video completion and two distinct eligible accounts recorded; simulated durable-store outage rolled back selection and recovered original playback, then reload recorded real activity")
    results.append("Actual local video mid-roll paused/resumed the original at its media position; video post-roll followed native original completion; both reached accepted natural video completion")
    (evidence/"analytics-acceptance.json").write_text(json.dumps({"impressions":expected_impressions,"clicks":expected_clicks,
        "events":Event.objects.count(),"deliveries":Fact.objects.count(),"results":results},indent=2),encoding="utf-8")


if __name__=="__main__":
    main(before_activity=coverage,after_activity=reporting,on_picture=deliberate_click,on_video=natural_completion,evidence_name="ads03-evidence")
