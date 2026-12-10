from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from apps.advertising.tests import test_delivery
from apps.advertising.models import (Organization, Campaign, Advertisement, AdvertisementDelivery,
    AdvertisementPerformance, AdvertisementAnalyticsCoverage)
from apps.core.models import SiteConfiguration
from apps.videos.models import Video
from apps.videos.tests.helpers import BUNNY
from apps.wallets.tests.helpers import LedgerFixtures, postings_enabled
from apps.wallets.models import JournalEntry


@BUNNY
class AnalyticsMigrationTests(TransactionTestCase):
    def test_ads02_records_and_posted_ledger_survive_without_fake_backfill(self):
        # TransactionTestCase flushes data-migration rows between classes. This
        # fixture must work after other migration tests, not only in isolation.
        from django.apps import apps
        from importlib import import_module
        import_module("apps.wallets.migrations.0003_platform_accounts").create_platform_accounts(apps, None)
        fixture=test_delivery.DeliveryTests(); fixture.setUp(); self.addCleanup(fixture.doCleanups)
        item=fixture.ad(); lease=fixture.select()
        ledger=LedgerFixtures(); ledger.root=fixture.root; ledger.verifier=fixture.root; ledger.make_accounts()
        with postings_enabled(): receipt=ledger.receive(1000)
        identities = {
            Organization:(fixture.org.pk,("display_name","verification_status")),
            Campaign:(fixture.campaign.pk,("name","kind","status","revision","organization_id","funding_status")),
            Advertisement:(item.pk,("name","status","revision","image_key","campaign_id")),
            Video:(fixture.original.pk,("title","provider","provider_video_id","publication_status")),
            AdvertisementDelivery:(lease.pk,("advertisement_id","state","revision","context_id","last_sequence")),
            SiteConfiguration:(1,("version","advertisers_enabled","advertisement_delivery_enabled")),
            JournalEntry:(receipt.pk,("status","total_amount","idempotency_key")),
        }
        before={model:model.objects.filter(pk=pk).values(*fields).get() for model,(pk,fields) in identities.items()}
        executor=MigrationExecutor(connection); leaves=executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([("advertising","0010_advertisement_ad_rotation_order_idx_and_more")])
            MigrationExecutor(connection).migrate(leaves)
            for model,(pk,fields) in identities.items():
                self.assertEqual(model.objects.filter(pk=pk).values(*fields).get(),before[model])
            self.assertFalse(AdvertisementPerformance.objects.exists())
            self.assertTrue(AdvertisementAnalyticsCoverage.objects.filter(pk=1).exists())
        finally: MigrationExecutor(connection).migrate(leaves)
