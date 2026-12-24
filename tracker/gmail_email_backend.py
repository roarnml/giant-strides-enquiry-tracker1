import base64
import logging

from django.core.mail.backends.base import BaseEmailBackend

from .google_calendar_auth import get_gmail_service


logger = logging.getLogger(__name__)


class GmailAPIEmailBackend(BaseEmailBackend):
    """Send Django emails through the Gmail API over HTTPS (port 443)."""

    def send_messages(self, email_messages):
        if not email_messages:
            return 0

        try:
            service = get_gmail_service()
        except Exception:
            if not self.fail_silently:
                raise
            logger.exception("Could not initialize Gmail API service.")
            return 0

        sent_count = 0

        for email_message in email_messages:
            recipients = email_message.recipients()
            if not recipients:
                continue

            try:
                raw_bytes = email_message.message().as_bytes()
                encoded_message = base64.urlsafe_b64encode(raw_bytes).decode("ascii")
                service.users().messages().send(
                    userId="me",
                    body={"raw": encoded_message},
                ).execute()
                sent_count += 1
            except Exception:
                if not self.fail_silently:
                    raise
                logger.exception(
                    "Gmail API failed to send email to %d recipient(s).",
                    len(recipients),
                )

        return sent_count
