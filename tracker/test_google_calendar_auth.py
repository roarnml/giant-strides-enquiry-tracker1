import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from google.oauth2.credentials import Credentials

from .google_calendar_auth import (
    load_google_credentials,
    save_google_credentials,
)
from .google_meet_service import (
    MeetingGenerationError,
    get_or_create_student_meeting,
    set_meeting_open_access,
)
from .models import Enquiry, Family, GoogleCalendarToken


@override_settings(
    GOOGLE_CALENDAR_ACCOUNT_EMAIL="calendar@example.test",
    GOOGLE_OAUTH_SCOPE="https://www.googleapis.com/auth/calendar.events.owned",
)
class GoogleCalendarTokenStorageTests(TestCase):
    def _make_credentials(self, token="access-1", refresh_token="refresh-1", expired=False):
        expiry = (
            datetime.now(timezone.utc) - timedelta(minutes=5)
            if expired
            else datetime.now(timezone.utc) + timedelta(hours=1)
        ).replace(tzinfo=None)
        return Credentials(
            token=token,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id="client-id",
            client_secret="client-secret",
            scopes=["https://www.googleapis.com/auth/calendar.events.owned"],
            expiry=expiry,
        )

    def test_save_and_load_credentials_from_database_without_token_file(self):
        with TemporaryDirectory() as tmpdir:
            missing_file = Path(tmpdir) / "does_not_exist.json"
            with override_settings(GOOGLE_CALENDAR_TOKEN_FILE=missing_file):
                save_google_credentials(self._make_credentials())

                self.assertFalse(missing_file.exists())
                record = GoogleCalendarToken.objects.get(
                    account_email="calendar@example.test"
                )
                self.assertEqual(json.loads(record.token_json)["refresh_token"], "refresh-1")

                loaded = load_google_credentials()
                self.assertEqual(loaded.token, "access-1")
                self.assertEqual(loaded.refresh_token, "refresh-1")

    def test_save_preserves_existing_refresh_token_from_database(self):
        save_google_credentials(self._make_credentials(token="old", refresh_token="keep-me"))
        save_google_credentials(self._make_credentials(token="new", refresh_token=None))

        record = GoogleCalendarToken.objects.get(account_email="calendar@example.test")
        data = json.loads(record.token_json)
        self.assertEqual(data["token"], "new")
        self.assertEqual(data["refresh_token"], "keep-me")

    def test_save_raises_when_no_refresh_token_exists(self):
        with TemporaryDirectory() as tmpdir:
            missing_file = Path(tmpdir) / "does_not_exist.json"
            with override_settings(GOOGLE_CALENDAR_TOKEN_FILE=missing_file):
                with self.assertRaises(ImproperlyConfigured):
                    save_google_credentials(self._make_credentials(refresh_token=None))

    def test_load_raises_when_neither_db_nor_file_exists(self):
        with TemporaryDirectory() as tmpdir:
            missing_file = Path(tmpdir) / "does_not_exist.json"
            with override_settings(GOOGLE_CALENDAR_TOKEN_FILE=missing_file):
                with self.assertRaisesMessage(
                    ImproperlyConfigured,
                    "Google Calendar has not been connected.",
                ):
                    load_google_credentials()

    def test_load_migrates_legacy_token_file_into_database(self):
        with TemporaryDirectory() as tmpdir:
            legacy_file = Path(tmpdir) / "google_calendar_token.json"
            legacy_file.write_text(self._make_credentials().to_json(), encoding="utf-8")

            with override_settings(GOOGLE_CALENDAR_TOKEN_FILE=legacy_file):
                loaded = load_google_credentials()

            self.assertEqual(loaded.refresh_token, "refresh-1")
            self.assertTrue(
                GoogleCalendarToken.objects.filter(
                    account_email="calendar@example.test"
                ).exists()
            )

    def test_load_refreshes_expired_credentials_and_persists_to_database(self):
        save_google_credentials(
            self._make_credentials(token="expired-token", refresh_token="refresh-1", expired=True)
        )

        def fake_refresh(self_cred, request):
            self_cred.token = "refreshed-token"
            self_cred.expiry = (datetime.now(timezone.utc) + timedelta(hours=1)).replace(
                tzinfo=None
            )

        with patch.object(Credentials, "refresh", fake_refresh):
            loaded = load_google_credentials()

        self.assertEqual(loaded.token, "refreshed-token")
        record = GoogleCalendarToken.objects.get(account_email="calendar@example.test")
        self.assertEqual(json.loads(record.token_json)["token"], "refreshed-token")

    def test_meet_service_surfaces_and_logs_improperly_configured(self):
        family = Family.objects.create(
            parent_name="Parent",
            parent_phone="+2348012345678",
            parent_email="parent@example.test",
            country="Nigeria",
        )
        enquiry = Enquiry.objects.create(
            family=family,
            child_name="Test Student",
            school_year="Year 10",
        )

        with TemporaryDirectory() as tmpdir:
            missing_file = Path(tmpdir) / "does_not_exist.json"
            with (
                override_settings(GOOGLE_CALENDAR_TOKEN_FILE=missing_file),
                self.assertLogs("tracker.google_meet_service", level="ERROR") as logs,
                self.assertRaisesMessage(
                    MeetingGenerationError,
                    "Google Calendar has not been connected.",
                ),
            ):
                get_or_create_student_meeting(enquiry)

        self.assertIn(
            "Google Calendar has not been connected.",
            "\n".join(logs.output),
        )

    @patch("tracker.google_meet_service.AuthorizedSession")
    def test_set_meeting_open_access_uses_two_step_meet_api(self, session_cls):
        session = session_cls.return_value
        session.get.return_value = type(
            "Resp",
            (),
            {
                "ok": True,
                "status_code": 200,
                "text": "",
                "json": lambda self: {
                    "name": "spaces/abcSPACE123",
                    "config": {"accessType": "RESTRICTED"},
                },
            },
        )()
        session.patch.return_value = type(
            "Resp",
            (),
            {"ok": True, "status_code": 200, "text": ""},
        )()

        result = set_meeting_open_access(
            "https://meet.google.com/abc-defg-hij",
            credentials=self._make_credentials(),
        )

        self.assertTrue(result)
        session.get.assert_called_once_with(
            "https://meet.googleapis.com/v2/spaces/abc-defg-hij",
            timeout=15,
        )
        session.patch.assert_called_once_with(
            "https://meet.googleapis.com/v2/spaces/abcSPACE123",
            params={"updateMask": "config.accessType"},
            json={"config": {"accessType": "OPEN"}},
            timeout=15,
        )
