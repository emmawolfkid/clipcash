from django.db import migrations
from django.utils import timezone


def start_coverage(apps, schema_editor):
    apps.get_model("advertising", "AdvertisementAnalyticsCoverage").objects.using(schema_editor.connection.alias).get_or_create(
        pk=1, defaults={"started_at": timezone.now()})


class Migration(migrations.Migration):
    dependencies = [("advertising", "0011_advertisementanalyticscoverage_and_more")]
    operations = [migrations.RunPython(start_coverage, migrations.RunPython.noop)]
