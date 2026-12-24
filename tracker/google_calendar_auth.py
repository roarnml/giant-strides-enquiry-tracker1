
import json

from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from .models import GoogleCalendarToken


def get_google_client_config():
    client_id = settings.GOOGLE_OAUTH_CLIENT_ID
    client_secret = settings.GOOGLE_OAUTH_CLIENT_SECRET
    redirect_uri = settings.GOOGLE_OAUTH_REDIRECT_URI

    if not client_id or not client_secret:
        raise ImproperlyConfigured(
            "Google OAuth client credentials are missing. "
            "Check your .env configuration."
        )

    if not redirect_uri:
        raise ImproperlyConfigured(
            "GOOGLE_OAUTH_REDIRECT_URI is not configured."
        )

    return {
        "web": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [redirect_uri],
        }
    }


def create_google_oauth_flow(
    state=None,
    code_verifier=None,
    autogenerate_code_verifier=False,
):
    """
    Create a Google OAuth flow.

    During authorization:
        autogenerate_code_verifier=True

    During callback:
        Supply the original code_verifier and keep
        autogenerate_code_verifier=False.
    """

    flow = Flow.from_client_config(
        get_google_client_config(),
        scopes=settings.GOOGLE_OAUTH_SCOPE.split(),
        state=state,
        code_verifier=code_verifier,
        autogenerate_code_verifier=autogenerate_code_verifier,
    )

    flow.redirect_uri = settings.GOOGLE_OAUTH_REDIRECT_URI

    return flow


def _get_account_email():
    account_email = (settings.GOOGLE_CALENDAR_ACCOUNT_EMAIL or "").strip().lower()
    if not account_email:
        raise ImproperlyConfigured(
            "GOOGLE_CALENDAR_ACCOUNT_EMAIL is not configured."
        )
    return account_email


def get_google_token_path():
    return Path(settings.GOOGLE_CALENDAR_TOKEN_FILE)


def _read_legacy_token_data():
    token_path = get_google_token_path()
    if not token_path.exists():
        return None
    try:
        return json.loads(token_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def save_google_credentials(credentials):
    """
    Save credentials atomically in the database.

    Preserve an existing refresh token if Google does not
    return a new one during a subsequent authorization or refresh.
    """

    account_email = _get_account_email()

    with transaction.atomic():
        existing = (
            GoogleCalendarToken.objects.select_for_update()
            .filter(account_email=account_email)
            .first()
        )

        token_data = json.loads(credentials.to_json())

        # Preserve the existing refresh token when necessary.
        if not token_data.get("refresh_token"):
            existing_data = None
            if existing:
                try:
                    existing_data = json.loads(existing.token_json)
                except (TypeError, json.JSONDecodeError):
                    existing_data = None
            if existing_data is None:
                existing_data = _read_legacy_token_data()
            if isinstance(existing_data, dict) and existing_data.get("refresh_token"):
                token_data["refresh_token"] = existing_data["refresh_token"]

        if not token_data.get("refresh_token"):
            raise ImproperlyConfigured(
                "Google did not provide a refresh token. "
                "Reconnect the Google account with offline access."
            )

        GoogleCalendarToken.objects.update_or_create(
            account_email=account_email,
            defaults={"token_json": json.dumps(token_data)},
        )


def load_google_credentials():
    account_email = _get_account_email()
    scopes = settings.GOOGLE_OAUTH_SCOPE.split()

    record = GoogleCalendarToken.objects.filter(
        account_email=account_email,
    ).first()

    migrated_from_file = False
    if record:
        try:
            token_data = json.loads(record.token_json)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ImproperlyConfigured(
                "The saved Google Calendar token is invalid. "
                "Reconnect the Google account."
            ) from exc
    else:
        token_data = _read_legacy_token_data()
        if token_data is None:
            raise ImproperlyConfigured(
                "Google Calendar has not been connected. "
                "Authorize the Google account first."
            )
        migrated_from_file = True

    try:
        credentials = Credentials.from_authorized_user_info(
            token_data,
            scopes=scopes,
        )
    except ValueError as exc:
        raise ImproperlyConfigured(
            "The Google Calendar credentials are invalid. "
            "Reconnect the Google account."
        ) from exc

    if credentials.expired and credentials.refresh_token:
        try:
            credentials.refresh(Request())
            save_google_credentials(credentials)
        except GoogleAuthError as exc:
            raise ImproperlyConfigured(
                "Google Calendar credentials could not be refreshed. "
                "Please reconnect the Google account."
            ) from exc
    elif migrated_from_file and credentials.valid and credentials.refresh_token:
        save_google_credentials(credentials)

    if not credentials.valid:
        raise ImproperlyConfigured(
            "Google Calendar credentials are invalid. "
            "Please authorize the account again."
        )

    return credentials


def get_google_calendar_service():
    credentials = load_google_credentials()

    return build(
        "calendar",
        "v3",
        credentials=credentials,
        cache_discovery=False,
    )


def get_gmail_service():
    credentials = load_google_credentials()

    return build(
        "gmail",
        "v1",
        credentials=credentials,
        cache_discovery=False,
    )
