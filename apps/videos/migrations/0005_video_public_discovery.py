from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("videos", "0004_video_advertisement_only")]
    operations = [migrations.AddField(
        model_name="video", name="public_discovery",
        field=models.BooleanField(default=False, db_default=False, editable=False),
    )]
