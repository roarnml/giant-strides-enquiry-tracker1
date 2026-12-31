from datetime import date, time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.signing import dumps
from django.test import TestCase, override_settings
from django.urls import reverse

from tracker.models import Enquiry, Family, Subject

from .models import JobAd, TutorApplication
from .services import format_job_ad_message, send_telegram_message


class TutorRecruitmentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="recruiter",
            password="recruiter-password",
            is_staff=True,
        )
        cls.english = Subject.objects.get(name="English")
        cls.maths = Subject.objects.get(name="Maths")

    def setUp(self):
        family = Family.objects.create(
            parent_name="Example Parent",
            parent_phone="+2348012345678",
            parent_email="parent@example.test",
            country="Nigeria",
        )
        self.enquiry = Enquiry.objects.create(
            family=family,
            child_name="Private Student Name",
            school_year="Year 5",
            preferred_assessment_date=date(2027, 2, 10),
            preferred_assessment_time=time(16, 30),
        )
        self.enquiry.subjects.set((self.english, self.maths))
        self.job_ad = JobAd.objects.create(
            enquiry=self.enquiry,
            status="sent",
        )
        self.application = TutorApplication.objects.create(
            job_ad=self.job_ad,
            subject=self.english,
            full_name="Applicant Tutor",
            email="tutor@example.test",
            whatsapp_number="+2348098765432",
            years_of_experience=4,
            demo_video="https://example.test/demo",
            cv="",
        )
        self.client.force_login(self.user)

    def test_job_ad_shows_per_subject_schedule_and_monthly_estimate_anonymously(self):
        self.enquiry.class_schedule = {
            str(self.english.pk): {"sat": "16:00", "tue": "16:00"},
            str(self.maths.pk): {"mon": "17:00", "wed": "16:00", "thu": "17:00"},
        }
        self.enquiry.tutor_hourly_rate_ngn = 5000
        self.enquiry.save(
            update_fields=("class_schedule", "tutor_hourly_rate_ngn")
        )

        message = format_job_ad_message(self.job_ad)

        self.assertIn("Online Tutor Opportunity - Nigeria", message)
        self.assertIn("Subjects: Maths, English", message)
        self.assertIn("• English: Tue: 16:00, Sat: 16:00 | 2 day(s)/week", message)
        self.assertIn("• Maths: Mon: 17:00, Wed: 16:00, Thu: 17:00 | 3 day(s)/week", message)
        self.assertIn("Tutor rate:\n• Maths: ₦60,000/month\n• English: ₦40,000/month", message)
        self.assertIn("Calculated at ₦5,000/hour.", message)
        self.assertNotIn("(1-hour lessons over 4 weeks)", message)
        self.assertNotIn(self.enquiry.child_name, message)
        self.assertNotIn("5000", message)
        self.assertNotIn("Student:", message)

    def test_job_ad_defaults_to_5000_hourly_rate_when_enquiry_rate_is_unset(self):
        self.enquiry.class_schedule = {
            str(self.english.pk): {"mon": "18:00"},
            str(self.maths.pk): {"tue": "18:00"},
        }
        self.enquiry.tutor_hourly_rate_ngn = None
        self.enquiry.save(
            update_fields=("class_schedule", "tutor_hourly_rate_ngn")
        )

        message = format_job_ad_message(self.job_ad)

        self.assertIn("• English: Mon: 18:00 | 1 day(s)/week", message)
        self.assertIn("• Maths: Tue: 18:00 | 1 day(s)/week", message)
        self.assertIn(
            "Tutor rate:\n• Maths: ₦20,000/month\n• English: ₦20,000/month",
            message,
        )
        self.assertIn("Calculated at ₦5,000/hour.", message)
        self.assertNotIn("(1-hour lessons over 4 weeks)", message)
        self.assertNotIn("To be confirmed", message)

    @override_settings(TELEGRAM_BOT_TOKEN=" 123456:secret-token ")
    @patch("recruitment.services.requests.post")
    def test_send_telegram_message_logs_api_description_on_400(self, post_mock):
        response = type(
            "Response",
            (),
            {
                "ok": False,
                "status_code": 400,
                "json": lambda self: {
                    "ok": False,
                    "error_code": 400,
                    "description": "Bad Request: chat not found",
                },
            },
        )()
        post_mock.return_value = response

        with self.assertLogs("recruitment.services", level="ERROR") as logs:
            result = send_telegram_message(" -1001234567890 ", "Test ad")

        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["http_status"], 400)
        self.assertEqual(result["error"], "Bad Request: chat not found")
        self.assertEqual(post_mock.call_args.kwargs["json"]["chat_id"], "-1001234567890")
        self.assertIn(
            "https://api.telegram.org/bot123456:secret-token/sendMessage",
            post_mock.call_args.args[0],
        )
        log_output = "\n".join(logs.output)
        self.assertIn("Bad Request: chat not found", log_output)
        self.assertNotIn("secret-token", log_output)

    def test_job_ad_uses_staff_entered_class_times_when_weekly_schedule_is_empty(self):
        self.enquiry.class_schedule = {}
        self.enquiry.proposed_classes = "Mon & Wed, 4-5pm (UK time)"
        self.enquiry.tutor_hourly_rate_ngn = 6000
        self.enquiry.family.country = "United Kingdom"
        self.enquiry.family.save(update_fields=("country",))
        self.enquiry.save(
            update_fields=(
                "class_schedule",
                "proposed_classes",
                "tutor_hourly_rate_ngn",
            )
        )

        message = format_job_ad_message(self.job_ad)

        self.assertIn("Schedule: Mon & Wed, 4-5pm (UK time)", message)
        self.assertIn("Tutor rate: ₦6,000/hour", message)
        self.assertNotIn("Lessons: Schedule to be confirmed", message)
        self.assertNotIn("Earning: To be confirmed", message)

    def test_public_tutor_application_page_does_not_reveal_student_name(self):
        token = dumps(
            {"job_ad_id": self.job_ad.pk},
            salt="tutor-application-salt",
        )

        response = self.client.get(
            reverse("recruitment:tutor_apply", kwargs={"token": token})
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.job_ad.ref_code)
        self.assertContains(response, "₦5,000 per hour")
        self.assertNotContains(response, self.enquiry.child_name)
        self.assertNotContains(response, "Student:")

    def test_public_tutor_application_accepts_valid_application(self):
        token = dumps(
            {"job_ad_id": self.job_ad.pk},
            salt="tutor-application-salt",
        )

        response = self.client.post(
            reverse("recruitment:tutor_apply", kwargs={"token": token}),
            {
                "subject": str(self.maths.pk),
                "full_name": "New Tutor",
                "email": "new-tutor@example.test",
                "whatsapp_number": "+2348012345678",
                "years_of_experience": "3",
                "demo_video": "https://example.test/demo",
                "cv_link": "https://drive.google.com/file/d/example",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "APPLICATION SUCCESSFULLY RECEIVED")
        application = TutorApplication.objects.get(full_name="New Tutor")
        self.assertEqual(application.subject, self.maths)
        self.assertEqual(application.years_of_experience, 3)
        self.assertEqual(
            application.cv_link,
            "https://drive.google.com/file/d/example",
        )
        self.assertFalse(application.cv.name)

    def test_public_tutor_application_renders_validation_errors_instead_of_server_error(self):
        token = dumps(
            {"job_ad_id": self.job_ad.pk},
            salt="tutor-application-salt",
        )

        response = self.client.post(
            reverse("recruitment:tutor_apply", kwargs={"token": token}),
            {
                "subject": str(self.maths.pk),
                "full_name": "New Tutor",
                "email": "not-an-email",
                "whatsapp_number": "+2348012345678",
                "years_of_experience": "not-a-number",
                "demo_video": "not-a-url",
                "cv_link": "not-a-url",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a valid email address.")
        self.assertContains(response, "Enter a whole number.")
        self.assertContains(response, "Enter a valid URL.")
        self.assertEqual(
            TutorApplication.objects.filter(full_name="New Tutor").count(),
            0,
        )

    @override_settings(
        DEFAULT_FROM_EMAIL="recruitment@example.test",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_reject_tutor_emails_application_reason_and_records_rejection(self):
        response = self.client.post(
            reverse("recruitment:reject_tutor", args=[self.application.pk]),
            {
                "reason_preset": "schedule_mismatch",
                "reason_custom": "Evening slots are unavailable.",
            },
        )

        self.assertRedirects(response, reverse("recruitment:ads_responded"))
        self.application.refresh_from_db()
        self.assertTrue(self.application.is_rejected)
        self.assertIsNotNone(self.application.rejected_at)
        self.assertIn("Evening slots are unavailable.", self.application.rejection_reason)
        self.assertFalse(self.application.is_approved)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.job_ad.ref_code, mail.outbox[0].subject)
        self.assertIn(self.application.application_ref, mail.outbox[0].body)
        self.assertIn("Availability does not match", mail.outbox[0].body)
        self.assertIn("Evening slots are unavailable.", mail.outbox[0].body)
        self.assertIn("Year 5", mail.outbox[0].body)
        self.assertIn("Nigeria", mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].to, [self.application.email])

    @override_settings(
        DEFAULT_FROM_EMAIL="recruitment@example.test",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    def test_reject_tutor_requires_reason(self):
        response = self.client.post(
            reverse("recruitment:reject_tutor", args=[self.application.pk]),
            {"reason_preset": "", "reason_custom": ""},
        )

        self.assertRedirects(response, reverse("recruitment:ads_responded"))
        self.application.refresh_from_db()
        self.assertFalse(self.application.is_rejected)
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(
        DEFAULT_FROM_EMAIL="recruitment@example.test",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    @patch("recruitment.services.send_mail", return_value=0)
    def test_rejection_email_failure_keeps_application_pending(self, send_mail_mock):
        response = self.client.post(
            reverse("recruitment:reject_tutor", args=[self.application.pk]),
            {"reason_preset": "other", "reason_custom": "Custom test reason."},
        )

        self.assertRedirects(response, reverse("recruitment:ads_responded"))
        self.application.refresh_from_db()
        self.assertFalse(self.application.is_rejected)
        self.assertEqual(self.application.rejection_reason, "")
        self.assertIsNone(self.application.rejected_at)
        self.assertTrue(send_mail_mock.called)

    @override_settings(
        DEFAULT_FROM_EMAIL="recruitment@example.test",
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    )
    @patch("recruitment.views.send_approval_notifications", return_value={})
    @patch(
        "recruitment.views.get_or_create_student_meeting",
        return_value=type("Meeting", (), {"meet_url": "https://meet.example.test/room"})(),
    )
    def test_multiple_tutors_can_be_approved_selected_and_reopened(
        self,
        meeting_mock,
        notifications_mock,
    ):
        second_app = TutorApplication.objects.create(
            job_ad=self.job_ad,
            subject=self.english,
            full_name="Second Tutor",
            email="second@example.test",
            whatsapp_number="+2348099999999",
            years_of_experience=6,
            demo_video="https://example.test/demo2",
            cv="",
        )

        # Approve both tutors for assessment on the same subject.
        self.client.post(
            reverse("recruitment:approve_tutor", args=[self.application.pk]),
            {"assessment_date": "", "assessment_time": ""},
        )
        self.client.post(
            reverse("recruitment:approve_tutor", args=[second_app.pk]),
            {"assessment_date": "", "assessment_time": ""},
        )

        self.application.refresh_from_db()
        second_app.refresh_from_db()
        self.assertTrue(self.application.is_approved)
        self.assertTrue(second_app.is_approved)
        # Subject stays open until admin selects a final tutor or marks filled!
        self.assertIn(self.english, self.job_ad.get_unassigned_subjects())

        # Selection page renders cleanly with both candidates and workload badge.
        sel_page = self.client.get(reverse("recruitment:tutor_selection"))
        self.assertEqual(sel_page.status_code, 200)
        self.assertContains(sel_page, "Applicant Tutor")
        self.assertContains(sel_page, "Second Tutor")
        self.assertContains(sel_page, "0 assigned students")

        # Select second_app as final tutor.
        response = self.client.post(
            reverse("recruitment:select_tutor", args=[second_app.pk]),
            {
                "selection_notes": "Great rapport with student.",
                "not_selected_reason": "Selected a tutor with more Year 5 experience.",
            },
        )
        self.assertRedirects(response, reverse("recruitment:tutor_selection"))

        self.application.refresh_from_db()
        second_app.refresh_from_db()
        self.assertTrue(second_app.is_selected)
        self.assertTrue(self.application.is_rejected)
        self.assertNotIn(self.english, self.job_ad.get_unassigned_subjects())
        # Chosen tutor + parent + unselected assessed tutor = 3 emails.
        self.assertEqual(len(mail.outbox), 3)
        subjects = " | ".join(m.subject for m in mail.outbox)
        self.assertIn("Selected as Tutor", subjects)
        self.assertIn("Your Tutor Has Been Selected", subjects)
        self.assertIn("Post-Assessment Update", subjects)

        # Reopen position.
        reopen_resp = self.client.post(
            reverse("recruitment:reopen_position", args=[self.job_ad.pk, self.english.pk])
        )
        self.assertRedirects(reopen_resp, reverse("recruitment:tutor_selection"))
        second_app.refresh_from_db()
        self.assertFalse(second_app.is_selected)
        self.assertIn(self.english, self.job_ad.get_unassigned_subjects())

    @patch("recruitment.views.send_approval_notifications", return_value={})
    @patch(
        "recruitment.views.get_or_create_student_meeting",
        return_value=type("Meeting", (), {"meet_url": "https://meet.example.test/room"})(),
    )
    def test_approval_uses_parent_preferred_assessment_date_and_time(
        self,
        meeting_mock,
        notifications_mock,
    ):
        response = self.client.post(
            reverse("recruitment:approve_tutor", args=[self.application.pk]),
            {"assessment_date": "", "assessment_time": ""},
        )

        self.assertRedirects(response, reverse("recruitment:ads_responded"))
        self.application.refresh_from_db()
        self.enquiry.refresh_from_db()
        self.assertTrue(self.application.is_approved)
        self.assertEqual(self.application.assessment_date, date(2027, 2, 10))
        self.assertEqual(self.application.assessment_time, time(16, 30))
        self.assertEqual(self.enquiry.assessment_date, date(2027, 2, 10))
        self.assertEqual(self.enquiry.assessment_time, time(16, 30))
        meeting_mock.assert_called_once_with(self.enquiry)
        notifications_mock.assert_called_once_with(self.application)

    def test_admin_recruitment_pages_render_responsive_nav_and_record_labels(self):
        reversed_enquiry = Enquiry.objects.create(
            family=self.enquiry.family,
            child_name="Reversed Student",
            school_year="Year 6",
        )
        JobAd.objects.create(
            enquiry=reversed_enquiry,
            status="reversed",
            reversal_reason="Test reversal",
        )

        for url_name, expected in (
            ("recruitment:ads_sent", 'data-label="Subjects Status"'),
            ("recruitment:ads_responded", 'data-label="Status / Action"'),
            ("recruitment:ads_reversed", 'data-label="Reversal Reason"'),
            ("recruitment:student_reports", 'class="gs-rec-nav"'),
        ):
            response = self.client.get(reverse(url_name))
            self.assertEqual(response.status_code, 200, url_name)
            self.assertContains(response, 'class="gs-rec-nav"')
            self.assertContains(response, 'class="staff-mobile-topbar"')
            self.assertContains(response, 'class="staff-bottom-nav"')
            self.assertContains(response, expected)

        detail_response = self.client.get(
            reverse("recruitment:student_full_detail", args=[self.enquiry.pk])
        )
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, 'class="gs-rec-nav"')
        self.assertContains(detail_response, "gs-responsive-table")

        subject_response = self.client.get(reverse("staff:subject_requests"))
        self.assertEqual(subject_response.status_code, 200)
        self.assertContains(subject_response, "staff-card-table")

    def test_ads_sent_count_is_distinct_from_tutor_responses(self):
        TutorApplication.objects.create(
            job_ad=self.job_ad,
            subject=self.english,
            full_name="Second Tutor",
            email="second-tutor@example.test",
            whatsapp_number="+2348099999999",
            years_of_experience=4,
            demo_video="https://example.test/demo2",
            cv_link="https://drive.google.com/file/d/example2",
        )

        response = self.client.get(reverse("recruitment:ads_sent"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["ads_sent_count"], 1)
        self.assertEqual(response.context["pending_approvals_count"], 2)
        self.assertContains(response, "color:#dc2626;")
        self.assertContains(response, "Maths (Vacant)")
