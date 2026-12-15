from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("videos", "0005_video_public_discovery")]

    operations = [migrations.AddField(
        model_name="video",
        name="public_playback",
        field=models.BooleanField(default=False, db_default=False, editable=False),
    )]
