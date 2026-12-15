from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase

from apps.advertising.models import Advertisement, Campaign
from apps.advertising.tests.helpers import AdvertisingTestCase
from apps.videos.tests.helpers import BUNNY


class AdvertisementMigrationTests(TransactionTestCase):
    def test_existing_advertiser_campaign_and_media_survive_forward_migration(self):
        old = [("advertising", "0004_campaign_funding")]
        new = [("advertising", "0008_advertisement_adv_creative_names_and_more")]
        try:
            MigrationExecutor(connection).migrate(old)
            with BUNNY:
                fixture = AdvertisingTestCase()
                fixture.setUp()
                campaign = fixture.running_campaign()
                identity = (campaign.pk, campaign.organization_id, campaign.video_id)
                before = (campaign.name, campaign.status, campaign.revision, campaign.approved_revision,
                          campaign.funding_status, campaign.demo_budget_amount, campaign.demo_reward_per_view)
            MigrationExecutor(connection).migrate(new)
            after = Campaign.objects.get(pk=identity[0])
            self.assertEqual((after.pk, after.organization_id, after.video_id), identity)
            self.assertEqual((after.name, after.status, after.revision, after.approved_revision,
                              after.funding_status, after.demo_budget_amount, after.demo_reward_per_view), before)
            self.assertEqual(after.kind, "VIDEO_VIEW")
            self.assertFalse(Advertisement.objects.exists())
            self.assertFalse(after.video.advertisement_only)
        finally:
            executor = MigrationExecutor(connection)
            executor.migrate(executor.loader.graph.leaf_nodes())
