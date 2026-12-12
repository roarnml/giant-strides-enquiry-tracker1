from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("tracker", "0015_enquiry_referral_source_and_more")]

    operations = [
        migrations.AlterField(
            model_name="enquiry",
            name="referral_source",
            field=models.CharField(
                blank=True,
                choices=[
                    ("facebook", "Facebook"),
                    ("instagram", "Instagram"),
                    ("linkedin", "LinkedIn"),
                    ("tiktok", "TikTok"),
                    ("email", "Email"),
                    ("referral", "Referral"),
                    ("other", "Any other"),
                ],
                max_length=30,
            ),
        ),
    ]
