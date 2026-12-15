from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from apps.advertising.models import Advertisement, Campaign
from apps.advertising.tests import test_delivery
from apps.core.models import SiteConfiguration
from apps.videos.tests.helpers import BUNNY


@BUNNY
class DeliveryMigrationTests(TransactionTestCase):
    def test_existing_advertiser_campaign_advertisement_survive_forward_migration(self):
        fixture = test_delivery.DeliveryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        item = fixture.ad()
        identity = (item.pk, item.campaign_id, item.campaign.organization_id)
        before = (item.name, item.image_key, item.status, item.revision, item.approved_revision)
        executor = MigrationExecutor(connection)
        leaves = executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([("advertising", "0008_advertisement_adv_creative_names_and_more"),
                              ("core", "0004_pin_function_search_path")])
            MigrationExecutor(connection).migrate(leaves)
            after = Advertisement.objects.get(pk=identity[0])
            self.assertEqual((after.pk, after.campaign_id, after.organization.pk), identity)
            self.assertEqual((after.name, after.image_key, after.status, after.revision, after.approved_revision), before)
            self.assertIsNone(after.last_selected_at)
            self.assertEqual(Campaign.objects.get(pk=identity[1]).kind, "PROMOTIONAL")
            self.assertFalse(SiteConfiguration.objects.get(pk=1).advertisement_delivery_enabled)
        finally:
            MigrationExecutor(connection).migrate(leaves)
