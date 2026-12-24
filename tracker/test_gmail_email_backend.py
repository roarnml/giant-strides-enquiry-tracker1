import base64
from email import message_from_bytes
from unittest.mock import MagicMock, patch

from django.core.mail import EmailMessage
from django.test import SimpleTestCase

from .gmail_email_backend import GmailAPIEmailBackend


class GmailAPIEmailBackendTests(SimpleTestCase):
    def _mock_service(self):
        service = MagicMock()
        service.users.return_value.messages.return_value.send.return_value.execute.return_value = {
            "id": "msg-123"
        }
        return service

    @patch("tracker.gmail_email_backend.get_gmail_service")
    def test_sends_plain_text_email_as_base64url_rfc2822(self, get_service_mock):
        service = self._mock_service()
        get_service_mock.return_value = service

        backend = GmailAPIEmailBackend(fail_silently=False)
        email = EmailMessage(
            subject="Tutor Approval",
            body="Your Google Meet link: https://meet.google.com/abc-defg-hij",
            from_email="Giant Strides <school@example.test>",
            to=["tutor@example.test"],
        )

        sent = backend.send_messages([email])

        self.assertEqual(sent, 1)
        send_call = service.users.return_value.messages.return_value.send
        send_call.assert_called_once()
        raw_encoded = send_call.call_args.kwargs["body"]["raw"]
        parsed = message_from_bytes(base64.urlsafe_b64decode(raw_encoded.encode("ascii")))
        self.assertEqual(parsed["Subject"], "Tutor Approval")
        self.assertEqual(parsed["To"], "tutor@example.test")
        self.assertIn("https://meet.google.com/abc-defg-hij", parsed.get_payload())

    @patch("tracker.gmail_email_backend.get_gmail_service")
    def test_sends_email_with_pdf_attachment(self, get_service_mock):
        service = self._mock_service()
        get_service_mock.return_value = service

        backend = GmailAPIEmailBackend(fail_silently=False)
        email = EmailMessage(
            subject="Assessment Report",
            body="Attached is the PDF report.",
            from_email="Giant Strides <school@example.test>",
            to=["parent@example.test"],
        )
        email.attach("report.pdf", b"%PDF-1.4 fake-pdf", "application/pdf")

        sent = backend.send_messages([email])

        self.assertEqual(sent, 1)
        raw_encoded = (
            service.users.return_value.messages.return_value.send.call_args.kwargs["body"]["raw"]
        )
        parsed = message_from_bytes(base64.urlsafe_b64decode(raw_encoded.encode("ascii")))
        self.assertTrue(parsed.is_multipart())
        pdf_parts = [
            part for part in parsed.walk() if part.get_content_type() == "application/pdf"
        ]
        self.assertEqual(len(pdf_parts), 1)
        self.assertEqual(pdf_parts[0].get_payload(decode=True), b"%PDF-1.4 fake-pdf")

    @patch("tracker.gmail_email_backend.get_gmail_service")
    def test_empty_message_list_returns_zero_without_calling_api(self, get_service_mock):
        backend = GmailAPIEmailBackend()
        self.assertEqual(backend.send_messages([]), 0)
        get_service_mock.assert_not_called()

    @patch("tracker.gmail_email_backend.get_gmail_service")
    def test_skips_message_without_recipients(self, get_service_mock):
        service = self._mock_service()
        get_service_mock.return_value = service
        backend = GmailAPIEmailBackend()
        email = EmailMessage(subject="No one", body="Hello", to=[])
        self.assertEqual(backend.send_messages([email]), 0)
        service.users.return_value.messages.return_value.send.assert_not_called()

    @patch("tracker.gmail_email_backend.get_gmail_service")
    def test_fail_silently_controls_exception_propagation(self, get_service_mock):
        service = MagicMock()
        service.users.return_value.messages.return_value.send.return_value.execute.side_effect = (
            RuntimeError("Gmail API error")
        )
        get_service_mock.return_value = service

        email = EmailMessage(subject="Test", body="Body", to=["user@example.test"])

        with self.assertRaises(RuntimeError):
            GmailAPIEmailBackend(fail_silently=False).send_messages([email])

        with self.assertLogs("tracker.gmail_email_backend", level="ERROR"):
            self.assertEqual(
                GmailAPIEmailBackend(fail_silently=True).send_messages([email]),
                0,
            )
