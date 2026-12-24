from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Enquiry, Subject


class LegalPagesAndConsentTests(TestCase):
    def _valid_submission(self, **overrides):
        maths = Subject.objects.get(name="Maths")
        data = {
            "parent_name": "Jordan Example",
            "parent_phone": "+2348012345678",
            "parent_email": "jordan@example.com",
            "location": "Nigeria",
            "time_zone": "Africa/Lagos",
            "child_count": "1",
            "accepted_terms": "on",
            "accepted_policy": "on",
            "website": "",
            "children-TOTAL_FORMS": "1",
            "children-INITIAL_FORMS": "0",
            "children-MIN_NUM_FORMS": "0",
            "children-MAX_NUM_FORMS": "5",
            "children-0-child_name": "Alex Example",
            "children-0-school_year": "Year 5",
            "children-0-preferred_assessment_date": (
                timezone.localdate() + timedelta(days=3)
            ).isoformat(),
            "children-0-preferred_assessment_time": "16:00",
            "children-0-subjects": [str(maths.pk)],
            f"children-0-schedule_{maths.pk}_days": ["mon"],
            f"children-0-schedule_{maths.pk}_mon": "16:00",
        }
        data.update(overrides)
        return data

    def test_privacy_policy_and_terms_urls_return_200_without_redirect(self):
        for path, expected_text in (
            ("/policy", "Privacy Policy"),
            ("/policy/", "Google API Services User Data Policy"),
            ("/terms", "Terms of Service"),
            ("/terms/", "Acceptance of Terms"),
        ):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, f"{path} did not return 200")
            self.assertContains(response, expected_text)

    def test_homepage_links_to_policy_and_terms_and_renders_checkboxes(self):
        response = self.client.get(reverse("tracker:enquiry_create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="/policy"')
        self.assertContains(response, 'href="/terms"')
        self.assertContains(response, 'name="accepted_terms"')
        self.assertContains(response, 'name="accepted_policy"')

    def test_enquiry_requires_both_terms_and_policy_acceptance(self):
        data = self._valid_submission()
        data.pop("accepted_terms")
        data.pop("accepted_policy")

        response = self.client.post(reverse("tracker:enquiry_create"), data)

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Please confirm that you have read and agree to the Terms of Service.",
        )
        self.assertContains(
            response,
            "Please confirm that you have read and agree to the Privacy Policy.",
        )
        self.assertEqual(Enquiry.objects.count(), 0)

    def test_valid_enquiry_saves_terms_and_policy_flags(self):
        response = self.client.post(
            reverse("tracker:enquiry_create"),
            self._valid_submission(),
        )

        self.assertRedirects(response, reverse("tracker:thank_you"))
        enquiry = Enquiry.objects.get()
        self.assertTrue(enquiry.accepted_terms)
        self.assertTrue(enquiry.accepted_policy)
