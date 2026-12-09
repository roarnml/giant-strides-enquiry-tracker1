from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from recruitment.models import JobAd
from recruitment.services import format_job_ad_message
from tracker.models import Enquiry, Family, Subject


class JobAdMessageAndReminderTests(TestCase):
    def setUp(self):
        self.family = Family.objects.create(
            parent_name="Parent Example",
            parent_phone="+2348030000000",
            parent_email="p@example.com",
            country="Nigeria",
        )
        self.enquiry = Enquiry.objects.create(
            family=self.family,
            child_name="Secret Childname",
            school_year="Year 7",
            class_schedule={"mon": "16:00", "wed": "16:00"},
            proposed_classes="Monday, Wednesday at 4:00 PM (WAT)",
        )
        self.enquiry.subjects.add(Subject.objects.get_or_create(name="Maths")[0])
        self.job_ad = JobAd.objects.get(enquiry=self.enquiry) if JobAd.objects.filter(enquiry=self.enquiry).exists() else JobAd.objects.create(enquiry=self.enquiry)

    def test_ad_hides_child_name_and_shows_class_days_and_time(self):
        message = format_job_ad_message(self.job_ad)
        self.assertNotIn("Secret Childname", message)
        self.assertIn("Class: Year 7", message)
        self.assertIn("Schedule: Monday, Wednesday at 4:00 PM (WAT)", message)
        self.assertIn("Lessons: 2 day(s) per week", message)
        self.assertIn("Subjects: Maths", message)

    def test_ad_without_schedule_says_to_be_confirmed(self):
        self.enquiry.class_schedule = {}
        self.enquiry.save()
        message = format_job_ad_message(self.job_ad)
        self.assertIn("Schedule: To be confirmed", message)
        self.assertNotIn("Lessons:", message)

    def test_reminder_command_only_picks_ads_older_than_twelve_hours(self):
        JobAd.objects.filter(pk=self.job_ad.pk).update(
            status="sent",
            reminder_sent=False,
            last_sent_at=timezone.now() - timedelta(hours=13),
        )
        with mock.patch(
            "recruitment.management.commands.send_ad_reminders.check_and_resend_unfilled_ad",
            return_value={"status": "reminder_accepted"},
        ) as resend:
            out = StringIO()
            call_command("send_ad_reminders", stdout=out)
        resend.assert_called_once_with(self.job_ad.pk)
        self.assertIn("sent 1 reminder", out.getvalue())

        JobAd.objects.filter(pk=self.job_ad.pk).update(
            last_sent_at=timezone.now() - timedelta(hours=2),
        )
        with mock.patch(
            "recruitment.management.commands.send_ad_reminders.check_and_resend_unfilled_ad"
        ) as resend:
            call_command("send_ad_reminders", stdout=StringIO())
        resend.assert_not_called()
