from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("recruitment", "0004_tutorapplication_is_rejected_and_more"),
    ]

    operations = [
        migrations.AlterField(
            model_name="tutorapplication",
            name="cv",
            field=models.FileField(blank=True, upload_to="tutor_cvs/"),
        ),
        migrations.AddField(
            model_name="tutorapplication",
            name="cv_link",
            field=models.URLField(blank=True, null=True),
        ),
    ]
