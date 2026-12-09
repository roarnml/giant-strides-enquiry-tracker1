from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from recruitment.models import JobAd
from recruitment.services import check_and_resend_unfilled_ad

REMINDER_AFTER_HOURS = 12


class Command(BaseCommand):
    help = (
        "Send the one-time 12 hour reminder for job ads that were sent "
        "but still have unfilled subjects. Run it every 15 to 30 minutes "
        "(for example as a Railway cron job)."
    )

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(hours=REMINDER_AFTER_HOURS)
        due = JobAd.objects.filter(
            status="sent",
            reminder_sent=False,
            last_sent_at__lte=cutoff,
        )
        checked = 0
        sent = 0
        for job_ad in due:
            checked += 1
            result = check_and_resend_unfilled_ad(job_ad.pk)
            if result.get("status") == "reminder_accepted":
                sent += 1
        self.stdout.write(
            f"Checked {checked} ad(s), sent {sent} reminder(s)."
        )
