from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tracker", "0016_update_referral_source_choices"),
    ]

    operations = [
        migrations.AddField(
            model_name="enquiry",
            name="tutor_hourly_rate_ngn",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
