import io
from datetime import timedelta
from unittest.mock import patch
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase, TransactionTestCase, Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from apps.advertising import delivery, performance, performance_events, creatives
from apps.advertising.models import (AdvertisementPerformance as Fact, AdvertisementPerformanceEvent as Event,
    AdvertisementDelivery, AdvertisementSession, Advertisement, Campaign)
from apps.advertising.tests import test_delivery
from apps.videos.tests.helpers import BUNNY
from apps.core.models import SiteConfiguration
from apps.reports import services as reports


@BUNNY
class PerformanceTests(TestCase):
    def setUp(self):
        self.f = test_delivery.DeliveryTests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.item = self.f.ad(destination_url="https://example.com/offer", cta_label="Visit", frequency_limit=10)
        self.row = self.f.select()
        self.token = delivery.token(self.row, self.f.request)
        self.period = reports.period_from()

    def send(self, kind, sequence, position=0, **kwargs):
        return delivery.event(self.f.request, self.token, kind, sequence, position, **kwargs)

    def totals(self):
        return performance.metrics(performance.bounded(Fact.objects.all(), self.period).aggregate(**performance.expressions(self.period)))

    def present(self): return self.send("presented", 1)

    def extra(self, member=None):
        video = self.f.published_video("Second library video")
        ctx = delivery.bootstrap(self.f.request, video.pk)
        return delivery.select(self.f.request, delivery.token(ctx, self.f.request), "PRE_ROLL")

    def test_durable_selection_snapshot(self):
        fact = Fact.objects.get(pk=self.row.pk)
        self.assertEqual((fact.organization_id,fact.campaign_id,fact.advertisement_id,fact.revision),
                         (self.f.org.pk,self.f.campaign.pk,self.item.pk,self.item.revision))
        self.assertEqual(fact.events.get().kind,"selected")
        self.assertNotEqual(fact.audience_key,str(self.f.member.pk))
        self.assertEqual(len(fact.audience_key),64)

    def test_selection_is_not_impression(self):
        self.assertEqual((self.totals()["selections"],self.totals()["impressions"]),(1,0))

    def test_hidden_presentation_refused(self):
        for kwargs in ({"visible":False},{"media_ready":False},{"visible_fraction":.49},{"visible_fraction":float('nan')}):
            with self.subTest(kwargs=kwargs), self.assertRaises(delivery.Unavailable): self.send("presented",1,**kwargs)
        self.assertEqual(Event.objects.count(),1)

    def test_failed_before_presentation_not_impression(self):
        self.send("failed",1)
        self.assertEqual((self.totals()["impressions"],self.totals()["before_failure"]),(0,1))

    def test_failure_after_presentation(self):
        self.present(); self.send("failed",2)
        self.assertEqual((self.totals()["impressions"],self.totals()["after_failure"]),(1,1))

    def test_media_readiness_loss_can_record_bound_failure(self):
        from apps.advertising import creative_media
        creative_media.storage().delete(self.item.image_key)
        self.send("failed",1)
        self.assertEqual((self.totals()["before_failure"],self.totals()["impressions"]),(1,0))

    def test_presentation_replay_and_refresh_deduplicate(self):
        self.present(); self.send("presented",1); self.send("presented",2)
        self.assertEqual(self.f.select().pk,self.row.pk)
        self.assertEqual(Event.objects.filter(kind="presented").count(),1)
        self.assertEqual(self.totals()["impressions"],1)

    def test_click_deduplicated_across_new_sequences(self):
        self.present(); self.send("click",2); self.send("click",3)
        self.assertEqual(Event.objects.filter(kind="click").count(),1)
        self.assertEqual((self.totals()["clicks"],self.totals()["ctr"]),(1,100))

    def test_click_before_presentation_rejected(self):
        with self.assertRaises(delivery.Unavailable): self.send("click",1)
        self.assertEqual(self.totals()["clicks"],0)

    def test_zero_denominators(self):
        for key in ("ctr","completion_rate","skip_rate","failure_rate"): self.assertEqual(self.totals()[key],0)

    def test_picture_cannot_start_video(self):
        self.present()
        with self.assertRaises(delivery.Unavailable): self.send("started",2)

    def test_video_started_completion_and_skip(self):
        video_ad = self.f.ad(name="Video", media_type="VIDEO", video=self.f.ad_video,
                             priority=1, skip_after_seconds=5, frequency_limit=10)
        row = self.extra(); token = delivery.token(row,self.f.request)
        delivery.event(self.f.request,token,"presented",1)
        with self.assertRaises(delivery.Unavailable): delivery.event(self.f.request,token,"completed",2,95000)
        delivery.event(self.f.request,token,"started",2)
        AdvertisementDelivery.objects.filter(pk=row.pk).update(started_at=timezone.now()-timedelta(seconds=96))
        delivery.event(self.f.request,token,"completed",3,95000)
        self.assertEqual((self.totals()["starts"],self.totals()["completions"],self.totals()["completion_rate"]),(1,1,100))

    def test_video_skip_reporting(self):
        self.f.ad(name="Video",media_type="VIDEO",video=self.f.ad_video,priority=1,skip_after_seconds=5)
        row = self.extra(); token=delivery.token(row,self.f.request)
        delivery.event(self.f.request,token,"presented",1); delivery.event(self.f.request,token,"started",2)
        AdvertisementDelivery.objects.filter(pk=row.pk).update(started_at=timezone.now()-timedelta(seconds=6))
        delivery.event(self.f.request,token,"skipped",3,6000)
        self.assertEqual((self.totals()["skips"],self.totals()["skip_rate"]),(1,100))

    def test_terminal_transition_rejected(self):
        self.send("failed",1)
        with self.assertRaises(delivery.Unavailable): self.send("presented",2)
        self.assertEqual(Event.objects.count(),2)

    def test_progress_is_not_durable_event_growth(self):
        self.present()
        for sequence in range(2,12): self.send("progress",sequence,1000)
        self.assertEqual(Event.objects.count(),2)

    def test_event_persistence_failure_rolls_back_state(self):
        with patch.object(Event.objects,"create",side_effect=DatabaseError("unavailable")), self.assertRaises(DatabaseError): self.present()
        self.row.refresh_from_db(); self.assertEqual(self.row.state,"SELECTED")
        self.assertIsNone(Fact.objects.get(pk=self.row.pk).presented_at)
        self.assertEqual(Event.objects.count(),1)
        self.present(); self.assertEqual(self.totals()["impressions"],1)

    def test_projection_failure_rolls_back_source_and_transition(self):
        with patch.object(Fact,"save",side_effect=DatabaseError("unavailable")), self.assertRaises(DatabaseError): self.present()
        self.row.refresh_from_db(); self.assertEqual(self.row.last_sequence,0)
        self.assertEqual(Event.objects.count(),1)

    def test_selection_persistence_failure_rolls_back_lease(self):
        video=self.f.published_video("Rollback original"); ctx=delivery.bootstrap(self.f.request,video.pk)
        with patch.object(Event.objects,"create",side_effect=DatabaseError("unavailable")), self.assertRaises(DatabaseError):
            delivery.select(self.f.request,delivery.token(ctx,self.f.request),"PRE_ROLL")
        self.assertEqual(AdvertisementDelivery.objects.count(),1)
        self.assertEqual(Fact.objects.count(),1)

    def test_receiver_failure_does_not_erase_accepted_event(self):
        def bad(**kwargs): raise RuntimeError("receiver unavailable")
        delivery.delivery_event.connect(bad,weak=False)
        try:
            with self.captureOnCommitCallbacks(execute=True): self.present()
        finally: delivery.delivery_event.disconnect(bad)
        self.assertEqual(Event.objects.filter(kind="presented").count(),1)

    def test_reconcile_is_idempotent_and_recovers_projection(self):
        self.present(); self.send("click",2)
        Fact.objects.filter(pk=self.row.pk).update(clicked_at=None)
        for _ in range(2): performance_events.reconcile(self.row.pk)
        self.assertEqual((self.totals()["clicks"],Event.objects.count()),(1,3))

    def test_reach_not_sum_of_daily_counts(self):
        self.present(); another=self.extra()
        delivery.event(self.f.request,delivery.token(another,self.f.request),"presented",1)
        old=timezone.now()-timedelta(days=1)
        Fact.objects.filter(pk=another.pk).update(presented_at=old)
        self.assertEqual((self.totals()["impressions"],self.totals()["audience"]),(2,1))
        built=performance.build(Fact.objects.all(),self.period)
        self.assertEqual(len(built["days"]),2)

    def test_distinct_members(self):
        self.present(); second=self.extra()
        delivery.event(self.f.request,delivery.token(second,self.f.request),"presented",1)
        Fact.objects.filter(pk=second.pk).update(audience_key="f"*64)
        self.assertEqual(self.totals()["audience"],2)

    def test_historical_names_and_revision_survive_archive(self):
        self.present()
        for action in ("pause","reopen"):
            self.item=creatives.transition(self.f.root,self.item,action,expected_revision=self.item.revision,expected_status=self.item.status)
        values={"name":"New name"}
        self.item=creatives.save(self.f.owner,self.f.campaign,values,item=self.item,expected_revision=self.item.revision)
        for action in ("end","archive"):
            self.item=creatives.transition(self.f.root,self.item,action,expected_revision=self.item.revision,expected_status=self.item.status)
        fact=Fact.objects.get(pk=self.row.pk)
        self.assertEqual((fact.advertisement_name,fact.revision),("Configured offer",1))
        self.assertEqual(self.totals()["impressions"],1)

    def test_history_survives_coordination_purge(self):
        self.present(); old=timezone.now()-timedelta(days=32)
        AdvertisementSession.objects.filter(pk=self.f.context.session_id).update(created_at=old,expires_at=old+timedelta(hours=2))
        call_command("purge_advertisement_sessions",stdout=io.StringIO())
        self.assertFalse(AdvertisementDelivery.objects.exists())
        self.assertEqual((Fact.objects.count(),Event.objects.count(),self.totals()["impressions"]),(1,2,1))

    def test_disabled_delivery_still_reports(self):
        self.present(); SiteConfiguration.objects.filter(pk=1).update(advertisement_delivery_enabled=False); cache.clear()
        self.f.client.force_login(self.f.root)
        response=self.f.client.get(reverse("administration:advertisement_performance"))
        self.assertEqual(response.status_code,200)
        self.assertContains(response,"switched off")

    def test_preview_produces_no_analytics(self):
        before=Event.objects.count()
        creatives.preview(self.f.root,self.item)
        self.assertEqual(Event.objects.count(),before)

    def test_cross_user_and_browser_replay_refused(self):
        other=Client(); other.force_login(self.f.owner)
        response=other.post(reverse("advertising:delivery"),{"action":"event","authorization":self.token,"event":"presented","sequence":1,
            "visible":True,"ready":True,"visible_fraction":1},content_type="application/json")
        self.assertEqual(response.status_code,409)
        self.assertEqual(self.totals()["impressions"],0)

    def test_expired_replay_refused(self):
        self.present()
        AdvertisementDelivery.objects.filter(pk=self.row.pk).update(created_at=timezone.now()-timedelta(hours=1),expires_at=timezone.now()-timedelta(seconds=1))
        with self.assertRaises(delivery.Unavailable): self.send("presented",1)

    def test_api_persistence_error_is_bounded_503(self):
        with patch.object(Event.objects,"create",side_effect=DatabaseError("unavailable")):
            response=self.f.post(action="event",authorization=self.token,event="presented",sequence=1,visible=True,ready=True,visible_fraction=1)
        self.assertEqual(response.status_code,503)
        self.row.refresh_from_db(); self.assertEqual(self.row.state,"SELECTED")

    def test_invalid_requests_are_throttled_even_when_transition_rolls_back(self):
        from apps.accounts.throttling import Throttle
        with patch("apps.advertising.delivery_views.DELIVERY_REQUESTS",Throttle("analytics-attempt-test",2,60)):
            self.assertEqual(self.f.post(action="invalid").status_code,400)
            self.assertEqual(self.f.post(action="invalid").status_code,400)
            self.assertEqual(self.f.post(action="invalid").status_code,429)
        self.assertEqual(Event.objects.count(),1)

    def test_filters_all_scope_dimensions(self):
        self.present()
        for data in ({"advertiser":self.f.org},{"campaign":self.f.campaign},{"advertisement":self.item},
                     {"placement":"PRE_ROLL"},{"media_type":"PICTURE"}):
            with self.subTest(data=data): self.assertEqual(performance.scope(type(self.f.org).objects.filter(pk=self.f.org.pk),data).count(),1)
        self.assertEqual(performance.scope(type(self.f.org).objects.all(),{"placement":"BANNER"}).count(),0)

    def test_timezone_boundaries_and_custom_period(self):
        config=SiteConfiguration.objects.get(pk=1); config.default_timezone="Africa/Dar_es_Salaam"; config.save(); cache.clear()
        form=performance.FilterForm({"period":"custom","first":"2026-12-01","last":"2026-12-01"},organizations=type(self.f.org).objects.all())
        self.assertTrue(form.is_valid(),form.errors)
        self.assertEqual(form.report_period.start.hour,0)
        self.assertEqual(form.report_period.start.utcoffset(),timedelta(hours=3))
        self.assertEqual(form.report_period.end-form.report_period.start,timedelta(days=1))

    def test_invalid_or_unbounded_period_refused(self):
        for first,last in (("2020-01-01","2026-01-01"),("2026-12-02","2026-12-01"),("bad","2026-12-01")):
            form=performance.FilterForm({"period":"custom","first":first,"last":last},organizations=type(self.f.org).objects.all())
            self.assertFalse(form.is_valid())

    def test_restricted_staff_permission(self):
        self.f.client.force_login(self.f.manager)
        self.assertEqual(self.f.client.get(reverse("administration:advertisement_performance")).status_code,403)

    def test_advertiser_cannot_filter_foreign_organization(self):
        self.f.client.force_login(self.f.owner)
        response=self.f.client.get(reverse("advertising:performance",args=[self.f.org.pk]),{"advertiser":"11111111-1111-1111-1111-111111111111"})
        self.assertEqual(response.status_code,400)

    def test_authorized_export_and_no_member_identifier(self):
        self.present(); self.f.client.force_login(self.f.root)
        response=self.f.client.get(reverse("administration:advertisement_performance_export"))
        self.assertEqual(response.status_code,200)
        self.assertIn("Configured offer",response.content.decode())
        self.assertNotIn(Fact.objects.get().audience_key,response.content.decode())
        self.assertNotIn(str(self.f.member.pk),response.content.decode())

    def test_unauthorized_export(self):
        self.f.client.force_login(self.f.manager)
        self.assertEqual(self.f.client.get(reverse("administration:advertisement_performance_export")).status_code,403)

    def test_csv_formula_protection(self):
        for value in ("=SUM(1)"," +SUM(1)","\t=1","\r@evil","-1","@SUM(1)"):
            self.assertTrue(performance.safe_cell(value).startswith("'"))

    def test_privacy_mask_and_rate_not_leaked(self):
        self.present(); self.send("click",2)
        values=performance.display(self.totals(),exact=False)
        self.assertIn("Fewer",str(values["impressions"]))
        self.assertEqual(str(values["ctr"]),"Withheld for privacy")

    def test_reporting_query_count_is_bounded(self):
        self.present()
        with CaptureQueriesContext(connection) as queries: performance.build(Fact.objects.all(),self.period)
        self.assertLessEqual(len(queries),12)

    def test_populated_source_dataset_keeps_query_count_bounded(self):
        from uuid import uuid4
        self.present()
        source=Fact.objects.get(pk=self.row.pk)
        rows=[]; events=[]
        for index in range(200):
            values={field.attname:getattr(source,field.attname) for field in Fact._meta.fields}
            values.update(id=uuid4(),audience_key=f"{index % 10:064x}")
            row=Fact(**values); rows.append(row)
            events.extend([Event(performance=row,kind="selected",sequence=0,occurred_at=row.selected_at),
                           Event(performance=row,kind="presented",sequence=1,occurred_at=row.presented_at)])
        Fact.objects.bulk_create(rows); Event.objects.bulk_create(events)
        with CaptureQueriesContext(connection) as queries:
            report=performance.build(Fact.objects.all(),self.period)
        self.assertEqual(report["totals"]["impressions"],"201")
        self.assertEqual(report["totals"]["audience"],"11")
        self.assertLessEqual(len(queries),12)

    def test_financial_and_reward_records_unchanged(self):
        from apps.viewing.models import WatchSession
        from apps.wallets.models import JournalEntry
        before=(WatchSession.objects.count(),JournalEntry.objects.count())
        self.present(); self.send("click",2); performance.build(Fact.objects.all(),self.period)
        self.assertEqual((WatchSession.objects.count(),JournalEntry.objects.count()),before)

    def test_event_uniqueness_database_constraint(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Event.objects.create(performance_id=self.row.pk,kind="selected",sequence=0,occurred_at=timezone.now())

    def test_english_and_kiswahili_templates(self):
        self.f.client.force_login(self.f.root)
        for lang in ("en","sw"):
            with translation.override(lang): self.assertEqual(self.f.client.get(reverse("administration:advertisement_performance")).status_code,200)


@BUNNY
class AnalyticsConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.f=test_delivery.DeliveryTests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.f.ad(); self.row=self.f.select(); self.token=delivery.token(self.row,self.f.request)

    def test_concurrent_presentations_persist_once(self):
        from apps.memberships.tests.test_concurrency import run_threads
        results=run_threads(4,lambda index: delivery.event(self.f.request,self.token,"presented",1))
        self.assertTrue(all(isinstance(row,AdvertisementDelivery) for row in results),results)
        self.assertEqual(Event.objects.filter(kind="presented").count(),1)

    def test_concurrent_reconciliation_does_not_increment_counts(self):
        from apps.memberships.tests.test_concurrency import run_threads
        delivery.event(self.f.request,self.token,"presented",1)
        results=run_threads(3,lambda index: performance_events.reconcile(self.row.pk))
        self.assertTrue(all(isinstance(row,Fact) for row in results),results)
        self.assertEqual(Event.objects.count(),2)
