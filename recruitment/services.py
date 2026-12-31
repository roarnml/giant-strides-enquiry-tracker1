# recruitment/services.py

import logging
from datetime import timedelta

import requests

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from .utils import (
    generate_salted_apply_url,
    generate_salted_report_url,
)


logger = logging.getLogger(__name__)


# =============================================================
# CONFIGURATION
# =============================================================

WHATSAPP_TIMEOUT = 20
TELEGRAM_TIMEOUT = 20

CONSOLE_EMAIL_BACKEND = (
    "django.core.mail.backends.console.EmailBackend"
)

REQUIRED_AD_CHANNELS = ("whatsapp", "telegram")

DEFAULT_TUTOR_HOURLY_RATE_NGN = 5000

REJECTION_REASON_PRESETS = [
    ("position_filled", "Position has been filled"),
    ("schedule_mismatch", "Availability does not match the student's schedule"),
    ("insufficient_experience", "Required teaching experience not met for this class level"),
    ("demo_or_cv_issue", "Incomplete or unsuitable demo video / CV submission"),
    ("subject_mismatch", "Qualification does not align closely with the requested subject"),
    ("assessment_outcome", "Not selected following the teaching assessment"),
    ("other", "Other (specify below)"),
]

REJECTION_REASON_LABELS = dict(REJECTION_REASON_PRESETS)


# =============================================================
# GENERAL HELPERS
# =============================================================

def _get_setting(name, default=None):
    return getattr(settings, name, default)


def _safe_error(exc, provider):
    if isinstance(exc, requests.exceptions.Timeout):
        return f"{provider} request timed out."

    if isinstance(exc, requests.exceptions.HTTPError):
        response = exc.response
        if response is None:
            return f"{provider} returned HTTP unknown."

        body = ""
        try:
            body = " ".join((response.text or "").split())[:300]
        except Exception:
            body = ""

        if body:
            return (
                f"{provider} returned HTTP {response.status_code}: {body}"
            )

        return f"{provider} returned HTTP {response.status_code}."

    if isinstance(exc, requests.exceptions.RequestException):
        return f"{provider} network request failed."

    return f"{provider} encountered an unexpected error."


def _channel_result(provider, attempted=False):
    return {
        "provider": provider,
        "attempted": attempted,
        "success": False,
        "status": "not_attempted",
        "message_id": None,
        "error": None,
    }


def _summarize_dispatch(results, job_ad):
    """
    WhatsApp OR Telegram determines recruitment dispatch success.

    Email is supplementary and is deliberately excluded from
    summary.any_success.
    """

    all_channels = ("telegram", "whatsapp", "email")

    successful_channels = [
        channel
        for channel in all_channels
        if results[channel]["success"]
    ]

    attempted_channels = [
        channel
        for channel in all_channels
        if results[channel]["attempted"]
    ]

    required_successful = [
        channel
        for channel in REQUIRED_AD_CHANNELS
        if results[channel]["success"]
    ]

    required_failed = [
        channel
        for channel in REQUIRED_AD_CHANNELS
        if not results[channel]["success"]
    ]

    results["summary"] = {
        "job_ad_id": job_ad.pk,
        "job_ad_ref": job_ad.ref_code,

        "required_channels": list(REQUIRED_AD_CHANNELS),

        "successful_channels": successful_channels,
        "attempted_channels": attempted_channels,

        "successful_count": len(successful_channels),
        "attempted_count": len(attempted_channels),

        "required_successful_channels": required_successful,
        "required_failed_channels": required_failed,

        "failed_channels": [
            channel
            for channel in attempted_channels
            if not results[channel]["success"]
        ],

        # This is the important field used by signals.py.
        # Email success alone cannot make this True.
        "any_success": bool(required_successful),

        "all_required_successful": (
            len(required_successful) == len(REQUIRED_AD_CHANNELS)
        ),

        "email_success": results["email"]["success"],
    }

    return results


def _build_reversal_reason(results):
    """Build an audit-friendly explanation for a reversed JobAd."""

    reasons = []

    for channel in REQUIRED_AD_CHANNELS:
        result = results[channel]

        error = (
            result.get("error")
            or result.get("status")
            or "No successful provider acceptance"
        )

        reasons.append(f"{channel.title()}: {error}")

    return (
        "Initial recruitment announcement failed. "
        "Neither WhatsApp nor Telegram accepted the announcement. "
        + " | ".join(reasons)
    )



def _update_job_ad_lifecycle(job_ad, results):
    """
    Update the initial dispatch lifecycle.

    WhatsApp OR Telegram accepted:
        pending -> sent

    Both fail:
        pending remains pending.

    Reversed advertisements cannot be automatically reactivated.

    A reminder dispatch must use update_lifecycle=False.
    """

    from .models import JobAd

    summary = results["summary"]

    if job_ad.status != "pending":
        logger.info(
            "Lifecycle update skipped for JobAd %s. Current status: %s",
            job_ad.pk,
            job_ad.status,
        )
        return

    if not summary.get("any_success", False):
        logger.warning(
            "No required channel accepted JobAd %s. "
            "It remains pending.",
            job_ad.pk,
        )
        return

    updated = JobAd.objects.filter(
        pk=job_ad.pk,
        status="pending",
    ).update(
        status="sent",
        last_sent_at=timezone.now(),
        reminder_sent=False,
    )

    job_ad.refresh_from_db(
        fields=[
            "status",
            "last_sent_at",
            "reminder_sent",
            "reversed_at",
            "reversal_reason",
        ]
    )

    if updated:
        logger.info(
            "JobAd %s marked SENT. Successful required channels: %s",
            job_ad.pk,
            summary.get("required_successful_channels", []),
        )
    else:
        logger.warning(
            "JobAd %s was not updated. Its status may have changed "
            "during dispatch.",
            job_ad.pk,
        )


# =============================================================
# SCHEDULE FORMATTING
# =============================================================

def format_schedule_info(class_schedule):
    if isinstance(class_schedule, dict) and class_schedule:
        formatted = ", ".join(
            f"{day}: {time}"
            for day, time in class_schedule.items()
        )
        return len(class_schedule), formatted

    if isinstance(class_schedule, list) and class_schedule:
        return (
            len(class_schedule),
            ", ".join(str(item) for item in class_schedule),
        )

    if isinstance(class_schedule, str) and class_schedule.strip():
        return 1, class_schedule.strip()

    if class_schedule:
        return 1, str(class_schedule)

    return 0, "To be confirmed"


def _schedule_for_subject(class_schedule, subject):
    if not isinstance(class_schedule, dict):
        return {}
    subject_schedule = class_schedule.get(str(subject.pk))
    if isinstance(subject_schedule, dict):
        return subject_schedule
    if class_schedule and all(
        day in {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
        for day in class_schedule
    ):
        return class_schedule
    return {}


# =============================================================
# RECRUITMENT MESSAGE FORMATTING
# =============================================================

def format_job_ad_message(job_ad, subjects_queryset=None):
    enquiry = job_ad.enquiry

    subjects = list(
        subjects_queryset
        if subjects_queryset is not None
        else enquiry.subjects.all()
    )
    subject_names = ", ".join(subject.name for subject in subjects) or "General"
    day_labels = {
        "mon": "Mon",
        "tue": "Tue",
        "wed": "Wed",
        "thu": "Thu",
        "fri": "Fri",
        "sat": "Sat",
        "sun": "Sun",
    }
    subject_details = []
    rate_details = []
    hourly_rate = enquiry.tutor_hourly_rate_ngn or DEFAULT_TUTOR_HOURLY_RATE_NGN
    for subject in subjects:
        schedule = _schedule_for_subject(enquiry.class_schedule, subject)
        scheduled_days = [
            (day, schedule[day])
            for day in day_labels
            if day in schedule and schedule[day]
        ]
        if scheduled_days:
            schedule_text = ", ".join(
                f"{day_labels[day]}: {lesson_time}"
                for day, lesson_time in scheduled_days
            )
            days_per_week = len(scheduled_days)
            subject_details.append(
                f"• {subject.name}: {schedule_text} | {days_per_week} day(s)/week"
            )
            monthly_earning = hourly_rate * days_per_week * 4
            rate_details.append(f"• {subject.name}: ₦{monthly_earning:,}/month")

    family = enquiry.family
    country = getattr(family, "country", None) or "International"

    apply_link = generate_salted_apply_url(job_ad.id)
    lines = [
        "NEW JOB ALERT",
        f"Reference: {job_ad.ref_code}",
        f"Online Tutor Opportunity - {country}",
        f"Class: {enquiry.school_year or 'To be confirmed'}",
        f"Subjects: {subject_names}",
    ]
    if subject_details:
        lines.extend(("", "Schedule:"))
        lines.extend(subject_details)
        if len(subject_details) < len(subjects):
            lines.append("Other subject schedules: To be confirmed.")
    else:
        lines.append(
            f"Schedule: {enquiry.proposed_classes or 'To be confirmed'}"
        )
    if rate_details:
        lines.extend(("", "Tutor rate:"))
        lines.extend(rate_details)
        if len(rate_details) < len(subjects):
            lines.append(
                f"• Other subjects: ₦{hourly_rate:,}/hour (schedule to be confirmed)"
            )
    else:
        lines.extend(("", f"Tutor rate: ₦{hourly_rate:,}/hour"))
    lines.extend(("", f"Apply: {apply_link}"))
    return "\n".join(lines)


# =============================================================
# WHATSAPP - GREEN API
# =============================================================

def _normalize_whatsapp_recipient(chat_id):
    if not isinstance(chat_id, str) or not chat_id.strip():
        return None

    chat_id = chat_id.strip()

    if chat_id.endswith("@g.us"):
        return chat_id

    if chat_id.endswith("@c.us"):
        return chat_id

    clean_number = "".join(
        character
        for character in chat_id
        if character.isdigit()
    )

    if not clean_number:
        return None

    return f"{clean_number}@c.us"


def _send_whatsapp_message(chat_id, text):
    instance_id = _get_setting("GREEN_API_ID_INSTANCE")
    api_token = _get_setting("GREEN_API_TOKEN")
    api_base = _get_setting("GREEN_API_URL")

    if not instance_id or not api_token or not api_base:
        return {
            "success": False,
            "provider": "green_api",
            "status": "configuration_error",
            "error": "Green API credentials or base URL are missing.",
        }

    recipient = _normalize_whatsapp_recipient(chat_id)

    if not recipient:
        return {
            "success": False,
            "provider": "green_api",
            "status": "invalid_recipient",
            "error": "Invalid or missing WhatsApp recipient.",
        }

    if not isinstance(text, str) or not text.strip():
        return {
            "success": False,
            "provider": "green_api",
            "status": "invalid_message",
            "error": "WhatsApp message cannot be empty.",
        }

    # Keep the corrected Green API URL structure.
    url = (
        f"{api_base.rstrip('/')}/"
        f"waInstance{instance_id}/"
        f"sendMessage/{api_token}"
    )

    payload = {
        "chatId": recipient,
        "message": text,
    }

    try:
        response = requests.post(
            url,
            json=payload,
            timeout=WHATSAPP_TIMEOUT,
        )

        response.raise_for_status()

        try:
            response_data = response.json()
        except ValueError:
            response_data = {}

        message_id = response_data.get("idMessage")

        if not message_id:
            return {
                "success": False,
                "provider": "green_api",
                "status": "unconfirmed",
                "error": (
                    "Green API did not confirm message acceptance."
                ),
                "http_status": response.status_code,
            }

        logger.info(
            "Green API accepted a WhatsApp message. Recipient type: %s.",
            "group" if recipient.endswith("@g.us") else "individual",
        )

        return {
            "success": True,
            "provider": "green_api",
            "status": "accepted",
            "message_id": message_id,
            "http_status": response.status_code,
        }

    except requests.exceptions.RequestException as exc:
        error = _safe_error(exc, "Green API")
        logger.error("%s", error)

        return {
            "success": False,
            "provider": "green_api",
            "status": "failed",
            "error": error,
        }

    except Exception:
        logger.exception("Unexpected Green API integration failure.")

        return {
            "success": False,
            "provider": "green_api",
            "status": "failed",
            "error": "Unexpected WhatsApp integration failure.",
        }


# =============================================================
# TELEGRAM
# =============================================================

def _send_telegram_message(chat_id, text):
    raw_token = _get_setting("TELEGRAM_BOT_TOKEN")
    bot_token = str(raw_token).strip() if raw_token is not None else ""
    normalized_chat_id = str(chat_id).strip() if chat_id is not None else ""

    if not bot_token or not normalized_chat_id:
        return {
            "success": False,
            "provider": "telegram",
            "status": "configuration_error",
            "error": "Telegram bot token or group ID is missing.",
        }

    if not isinstance(text, str) or not text.strip():
        return {
            "success": False,
            "provider": "telegram",
            "status": "invalid_message",
            "error": "Telegram message cannot be empty.",
        }

    url = (
        f"https://api.telegram.org/"
        f"bot{bot_token}/sendMessage"
    )

    payload = {
        "chat_id": normalized_chat_id,
        "text": text,
    }

    try:
        response = requests.post(
            url,
            json=payload,
            timeout=TELEGRAM_TIMEOUT,
        )

        try:
            response_data = response.json()
        except ValueError:
            response_data = {}

        if not response.ok or response_data.get("ok") is not True:
            description = (
                response_data.get("description")
                or f"Telegram returned HTTP {response.status_code}."
            )
            error_code = response_data.get("error_code", response.status_code)

            logger.error(
                "Telegram rejected a recruitment announcement "
                "(HTTP %s, code %s): %s",
                response.status_code,
                error_code,
                description,
            )

            return {
                "success": False,
                "provider": "telegram",
                "status": "rejected",
                "error": description,
                "http_status": response.status_code,
            }

        message_id = (
            response_data.get("result", {}).get("message_id")
        )

        logger.info("Telegram accepted recruitment announcement.")

        return {
            "success": True,
            "provider": "telegram",
            "status": "accepted",
            "message_id": message_id,
            "http_status": response.status_code,
        }

    except requests.exceptions.RequestException as exc:
        error = _safe_error(exc, "Telegram")
        logger.error("%s", error)

        return {
            "success": False,
            "provider": "telegram",
            "status": "failed",
            "error": error,
        }

    except Exception:
        logger.exception("Unexpected Telegram integration failure.")

        return {
            "success": False,
            "provider": "telegram",
            "status": "failed",
            "error": "Unexpected Telegram integration failure.",
        }


# =============================================================
# EMAIL
# =============================================================

def _send_tutors_email(subject, message, recipient=None):
    """
    Send email to an explicitly supplied recipient.

    If recipient is omitted, use TUTORS_GROUP_EMAIL.

    Console backend output is not counted as actual delivery.
    """

    recipient = recipient or _get_setting("TUTORS_GROUP_EMAIL")
    from_email = _get_setting("DEFAULT_FROM_EMAIL")

    if not recipient or not from_email:
        logger.warning(
            "Email skipped: recipient or sender address is missing "
            "(recipient_set=%s, from_email_set=%s).",
            bool(recipient),
            bool(from_email),
        )
        return {
            "success": False,
            "provider": "django_email",
            "status": "configuration_error",
            "error": "Email recipient or sender address is missing.",
        }

    if recipient.lower().endswith(
        ("@example.com", "@example.org", "@example.net")
    ):
        logger.warning(
            "Email skipped: placeholder recipient domain (%s).",
            recipient.split("@")[-1],
        )
        return {
            "success": False,
            "provider": "django_email",
            "status": "placeholder_recipient",
            "error": "The configured email address is a placeholder.",
        }

    email_backend = _get_setting("EMAIL_BACKEND", "")

    try:
        sent_count = send_mail(
            subject=subject,
            message=message,
            from_email=from_email,
            recipient_list=[recipient],
            fail_silently=False,
        )

        if email_backend == CONSOLE_EMAIL_BACKEND:
            logger.info(
                "Email written to console backend only; "
                "no external email was delivered."
            )

            return {
                "success": False,
                "provider": "django_email",
                "status": "console_only",
                "error": (
                    "Console backend is active. No external email "
                    "was delivered."
                ),
            }

        if sent_count == 1:
            logger.info("Email backend accepted an email.")

            return {
                "success": True,
                "provider": "django_email",
                "status": "accepted_by_backend",
            }

        logger.warning(
            "Email backend did not confirm submission (sent_count=%s).",
            sent_count,
        )
        return {
            "success": False,
            "provider": "django_email",
            "status": "not_accepted",
            "error": "Email backend did not confirm submission.",
        }

    except Exception:
        logger.exception("Email dispatch failed.")

        return {
            "success": False,
            "provider": "django_email",
            "status": "failed",
            "error": "Email dispatch failed.",
        }


def record_notification(
    channel,
    recipient,
    result,
    subject="",
    message="",
    application=None,
    job_ad=None,
    enquiry=None,
):
    """Save one send attempt to NotificationLog. Never raises."""
    try:
        from .models import NotificationLog

        result = result or {}
        preview = ""
        if isinstance(message, str):
            preview = message.strip()[:500]

        NotificationLog.objects.create(
            channel=channel,
            provider=str(result.get("provider") or ""),
            recipient="" if recipient is None else str(recipient)[:255],
            subject=str(subject or "")[:255],
            message_preview=preview,
            success=bool(result.get("success", False)),
            status=str(result.get("status") or "")[:50],
            message_id=str(result.get("message_id") or "")[:255],
            error=str(result.get("error") or ""),
            application=application,
            job_ad=job_ad,
            enquiry=enquiry,
        )
    except Exception:
        logger.exception("Could not save notification log entry.")


def send_whatsapp_message(chat_id, text, application=None):
    result = _send_whatsapp_message(chat_id, text)
    enquiry = None
    job_ad = None
    if application is not None:
        job_ad = application.job_ad
        enquiry = job_ad.enquiry
    record_notification(
        channel="whatsapp",
        recipient=chat_id,
        result=result,
        message=text,
        application=application,
        job_ad=job_ad,
        enquiry=enquiry,
    )
    return result


def send_telegram_message(chat_id, text, application=None):
    result = _send_telegram_message(chat_id, text)
    record_notification(
        channel="telegram",
        recipient=chat_id,
        result=result,
        message=text,
        application=application,
    )
    return result


def send_tutors_email(subject, message, recipient=None, application=None):
    result = _send_tutors_email(subject, message, recipient=recipient)
    enquiry = None
    job_ad = None
    if application is not None:
        job_ad = application.job_ad
        enquiry = job_ad.enquiry
    record_notification(
        channel="email",
        recipient=(
            recipient
            or _get_setting("TUTORS_GROUP_EMAIL")
            or ""
        ),
        result=result,
        subject=subject,
        message=message,
        application=application,
        job_ad=job_ad,
        enquiry=enquiry,
    )
    return result


# =============================================================
# UNIFIED RECRUITMENT DISPATCH
# =============================================================

def dispatch_ad_to_groups(
    job_ad,
    subjects_queryset=None,
    update_lifecycle=True,
):
    """
    Dispatch through Telegram, WhatsApp and supplementary email.

    Option A:
        WhatsApp OR Telegram accepted -> JobAd sent.
        Both failed -> JobAd reversed.

    Email never determines the JobAd lifecycle.

    Set update_lifecycle=False for reminder dispatches so a failed
    reminder cannot reverse an already-sent JobAd.
    """

    results = {
        "telegram": _channel_result("telegram"),
        "whatsapp": _channel_result("green_api"),
        "email": _channel_result("django_email"),
    }

    try:
        message = format_job_ad_message(
            job_ad,
            subjects_queryset=subjects_queryset,
        )

    except Exception:
        logger.exception(
            "Could not format recruitment advertisement %s.",
            job_ad.pk,
        )

        for channel in results.values():
            channel["status"] = "message_format_error"
            channel["error"] = (
                "Recruitment message could not be generated."
            )

        results = _summarize_dispatch(results, job_ad)

        if update_lifecycle:
            _update_job_ad_lifecycle(job_ad, results)

        return results

    # ---------------------------------------------------------
    # TELEGRAM
    # ---------------------------------------------------------

    telegram_group_id = _get_setting(
        "TELEGRAM_TUTORS_GROUP_ID"
    )

    telegram_configured = bool(
        _get_setting("TELEGRAM_BOT_TOKEN")
        and telegram_group_id
    )

    results["telegram"]["attempted"] = telegram_configured

    if telegram_configured:
        telegram_result = send_telegram_message(
            telegram_group_id,
            message,
        )

        results["telegram"].update(telegram_result)

    else:
        results["telegram"].update({
            "status": "configuration_error",
            "error": "Telegram bot token or group ID is missing.",
        })

        logger.warning(
            "Telegram announcement skipped: configuration incomplete."
        )

    # ---------------------------------------------------------
    # WHATSAPP
    # ---------------------------------------------------------

    whatsapp_group_id = _get_setting(
        "WHATSAPP_TUTORS_GROUP_ID"
    )

    whatsapp_configured = bool(
        _get_setting("GREEN_API_ID_INSTANCE")
        and _get_setting("GREEN_API_TOKEN")
        and _get_setting("GREEN_API_URL")
        and whatsapp_group_id
    )

    results["whatsapp"]["attempted"] = whatsapp_configured

    if whatsapp_configured:
        whatsapp_result = send_whatsapp_message(
            whatsapp_group_id,
            message,
        )

        results["whatsapp"].update(whatsapp_result)

    else:
        results["whatsapp"].update({
            "status": "configuration_error",
            "error": (
                "WhatsApp group ID or Green API configuration is missing."
            ),
        })

        logger.warning(
            "WhatsApp announcement skipped: configuration incomplete."
        )

    # ---------------------------------------------------------
    # SUPPLEMENTARY EMAIL
    # ---------------------------------------------------------

    tutors_email = _get_setting("TUTORS_GROUP_EMAIL")

    results["email"]["attempted"] = bool(
        tutors_email and _get_setting("DEFAULT_FROM_EMAIL")
    )

    if results["email"]["attempted"]:
        email_result = send_tutors_email(
            subject=f"New Job Alert - Ref: {job_ad.ref_code}",
            message=message,
            recipient=tutors_email,
        )

        results["email"].update(email_result)

    else:
        results["email"].update({
            "status": "configuration_error",
            "error": "Tutors email or sender address is missing.",
        })

    # ---------------------------------------------------------
    # SUMMARY AND LIFECYCLE
    # ---------------------------------------------------------

    results = _summarize_dispatch(results, job_ad)

    if update_lifecycle:
        _update_job_ad_lifecycle(job_ad, results)

    logger.info(
        "Recruitment dispatch completed. Ref: %s | "
        "Required successes: %s | Attempted: %s | JobAd status: %s",
        job_ad.ref_code,
        results["summary"]["required_successful_channels"],
        results["summary"]["attempted_channels"],
        getattr(job_ad, "status", "unknown"),
    )

    return results


# =============================================================
# 12-HOUR UNFILLED AD REMINDER
# =============================================================


def check_and_resend_unfilled_ad(job_ad_id):
    """
    Send one 12-hour reminder for remaining unassigned subjects.

    Only sent advertisements qualify.

    A successful reminder updates last_sent_at and reminder_sent.
    A failed reminder does not reverse the original advertisement.
    """

    from .models import JobAd

    try:
        job_ad = JobAd.objects.select_related(
            "enquiry",
            "enquiry__family",
        ).get(pk=job_ad_id)

    except JobAd.DoesNotExist:
        logger.warning(
            "Reminder skipped: JobAd %s does not exist.",
            job_ad_id,
        )

        return {
            "success": False,
            "status": "job_ad_not_found",
        }

    if job_ad.status != "sent":
        logger.info(
            "Reminder skipped for JobAd %s because its status is %s.",
            job_ad_id,
            job_ad.status,
        )

        return {
            "success": False,
            "status": "job_ad_not_active",
            "job_ad_id": job_ad_id,
        }

    # Prevent duplicate reminders if the task was scheduled more than once.
    if job_ad.reminder_sent:
        logger.info(
            "Reminder skipped for JobAd %s because its reminder "
            "has already been sent.",
            job_ad_id,
        )

        return {
            "success": True,
            "status": "reminder_already_sent",
            "job_ad_id": job_ad_id,
        }

    unassigned_subjects = job_ad.get_unassigned_subjects()

    if not unassigned_subjects.exists():
        logger.info(
            "No unassigned subjects remain for JobAd %s.",
            job_ad_id,
        )

        return {
            "success": True,
            "status": "fully_assigned",
            "job_ad_id": job_ad_id,
        }

    logger.info(
        "Unassigned subjects remain for JobAd %s. "
        "Starting reminder dispatch.",
        job_ad_id,
    )

    results = dispatch_ad_to_groups(
        job_ad,
        subjects_queryset=unassigned_subjects,
        update_lifecycle=False,
    )

    summary = results.get("summary", {})

    if summary.get("any_success", False):
        updated = JobAd.objects.filter(
            pk=job_ad_id,
            status="sent",
            reminder_sent=False,
        ).update(
            last_sent_at=timezone.now(),
            reminder_sent=True,
        )

        if updated:
            logger.info(
                "Reminder accepted by at least one required channel "
                "for JobAd %s.",
                job_ad_id,
            )

            return {
                "success": True,
                "status": "reminder_accepted",
                "job_ad_id": job_ad_id,
                "dispatch": results,
            }

        logger.warning(
            "Reminder was accepted, but JobAd %s was not updated. "
            "Its status may have changed during dispatch.",
            job_ad_id,
        )

        return {
            "success": False,
            "status": "reminder_not_recorded",
            "job_ad_id": job_ad_id,
            "dispatch": results,
        }

    logger.warning(
        "Reminder failed for JobAd %s. "
        "The original advertisement remains sent.",
        job_ad_id,
    )

    return {
        "success": False,
        "status": "reminder_failed",
        "job_ad_id": job_ad_id,
        "dispatch": results,
    }


# =============================================================
# APPLICATION DETAILS & TUTOR WORKLOAD HELPERS
# =============================================================

def _normalize_email(email):
    return (email or "").strip().casefold()


def _normalize_phone(phone):
    return "".join(ch for ch in (phone or "") if ch.isdigit())


def _subject_schedule_text(enquiry, subject):
    day_labels = {
        "mon": "Mon",
        "tue": "Tue",
        "wed": "Wed",
        "thu": "Thu",
        "fri": "Fri",
        "sat": "Sat",
        "sun": "Sun",
    }
    schedule = _schedule_for_subject(enquiry.class_schedule, subject)
    scheduled_days = [
        (day, schedule[day])
        for day in day_labels
        if day in schedule and schedule[day]
    ]
    if scheduled_days:
        times = ", ".join(f"{day_labels[d]} {t}" for d, t in scheduled_days)
        return f"{times} ({len(scheduled_days)} day(s)/week)"
    return enquiry.proposed_classes or "To be confirmed"


def build_application_details_block(application):
    job_ad = application.job_ad
    enquiry = job_ad.enquiry
    country = getattr(enquiry.family, "country", None) or "Online"
    applied_str = (
        timezone.localtime(application.applied_at).strftime("%d %b %Y, %H:%M")
        if application.applied_at
        else "Unknown"
    )
    schedule_str = _subject_schedule_text(enquiry, application.subject)
    return (
        f"Application ID: {application.application_ref}\n"
        f"Job Reference: {job_ad.ref_code}\n"
        f"Subject: {application.subject.name}\n"
        f"Class / Year: {enquiry.school_year or 'To be confirmed'}\n"
        f"Country: {country}\n"
        f"Schedule: {schedule_str}\n"
        f"Date Applied: {applied_str}"
    )


def attach_tutor_workload(applications):
    """
    Annotate each TutorApplication object with:
      - workload_selected_count: distinct students where is_selected=True
      - workload_assessment_count: distinct students approved for assessment
        (not yet selected and not rejected)
    Matches returning tutors by normalized email (or phone if email is blank).
    """
    from .models import TutorApplication

    apps = list(applications)
    if not apps:
        return apps

    emails = {_normalize_email(app.email) for app in apps if app.email}
    phones = {_normalize_phone(app.whatsapp_number) for app in apps if app.whatsapp_number}

    all_records = TutorApplication.objects.filter(
        is_approved=True,
    ).select_related("job_ad")

    selected_by_email = {}
    selected_by_phone = {}
    assess_by_email = {}
    assess_by_phone = {}

    for record in all_records:
        email_key = _normalize_email(record.email)
        phone_key = _normalize_phone(record.whatsapp_number)
        enquiry_id = record.job_ad.enquiry_id

        if record.is_selected:
            if email_key and email_key in emails:
                selected_by_email.setdefault(email_key, set()).add(enquiry_id)
            if phone_key and phone_key in phones:
                selected_by_phone.setdefault(phone_key, set()).add(enquiry_id)
        elif not record.is_rejected:
            if email_key and email_key in emails:
                assess_by_email.setdefault(email_key, set()).add(enquiry_id)
            if phone_key and phone_key in phones:
                assess_by_phone.setdefault(phone_key, set()).add(enquiry_id)

    for app in apps:
        email_key = _normalize_email(app.email)
        phone_key = _normalize_phone(app.whatsapp_number)
        selected_ids = set(selected_by_email.get(email_key, ())) | set(
            selected_by_phone.get(phone_key, ())
        )
        assess_ids = set(assess_by_email.get(email_key, ())) | set(
            assess_by_phone.get(phone_key, ())
        )
        app.workload_selected_count = len(selected_ids)
        app.workload_assessment_count = len(assess_ids)

    return apps


def send_rejection_email(application, reason):
    job_ad = application.job_ad
    details_block = build_application_details_block(application)
    return send_tutors_email(
        subject=(
            f"Application Update — {application.subject.name} "
            f"(Ref: {job_ad.ref_code})"
        ),
        message=(
            f"Dear {application.full_name},\n\n"
            "Thank you for applying to teach with Giant Strides Online School.\n\n"
            "Below is an update on your application:\n\n"
            f"{details_block}\n"
            "Decision: Not Selected\n"
            f"Reason: {reason}\n\n"
            "If you have any questions about this decision, please reply to this email "
            f"and quote your Application ID ({application.application_ref}) and "
            f"Job Reference ({job_ad.ref_code}).\n\n"
            "We appreciate the time you took to apply and encourage you to watch for "
            "future teaching opportunities.\n\n"
            "Kind regards,\n"
            "Recruitment Team\n"
            "Giant Strides Online School"
        ),
        recipient=application.email,
    )


def send_post_assessment_not_selected_email(application, reason):
    job_ad = application.job_ad
    details_block = build_application_details_block(application)
    return send_tutors_email(
        subject=(
            f"Post-Assessment Update — {application.subject.name} "
            f"(Ref: {job_ad.ref_code})"
        ),
        message=(
            f"Dear {application.full_name},\n\n"
            "Thank you for completing the teaching assessment with Giant Strides Online School.\n\n"
            "Below is the outcome for this opportunity:\n\n"
            f"{details_block}\n"
            "Decision: Not Selected After Assessment\n"
            f"Reason: {reason}\n\n"
            "If you have any questions, please reply to this email and quote "
            f"{application.application_ref} / {job_ad.ref_code}.\n\n"
            "Thank you again for your time and dedication. We hope to work with you on "
            "upcoming opportunities.\n\n"
            "Kind regards,\n"
            "Recruitment & Academic Team\n"
            "Giant Strides Online School"
        ),
        recipient=application.email,
    )


def send_final_selection_notifications(application, notes=""):
    enquiry = application.job_ad.enquiry
    family = enquiry.family
    details_block = build_application_details_block(application)
    meeting_link = application.assessment_link or "To be provided"
    note_line = f"\nNotes: {notes}\n" if notes else ""

    results = {}

    if application.email:
        results["tutor_email"] = send_tutors_email(
            subject=(
                f"Congratulations! Selected as Tutor — {application.subject.name} "
                f"(Ref: {application.job_ad.ref_code})"
            ),
            message=(
                f"Dear {application.full_name},\n\n"
                "Congratulations! Following the teaching assessment, you have been selected "
                f"as the tutor for {enquiry.child_name}.\n\n"
                f"{details_block}\n"
                "Decision: Selected as Final Tutor\n"
                f"{note_line}\n"
                f"Student Google Meet Link:\n{meeting_link}\n\n"
                "Our academic team will reach out with final onboarding and lesson start details.\n\n"
                "Kind regards,\n"
                "Recruitment & Academic Team\n"
                "Giant Strides Online School"
            ),
            recipient=application.email,
        )
    else:
        results["tutor_email"] = {"success": False, "error": "No tutor email saved."}

    if family.parent_email:
        results["parent_email"] = send_tutors_email(
            subject=(
                f"Your Tutor Has Been Selected — {enquiry.child_name} "
                f"({application.subject.name})"
            ),
            message=(
                f"Dear {family.parent_name},\n\n"
                f"We are delighted to confirm that {application.full_name} has been selected "
                f"as {enquiry.child_name}'s tutor for {application.subject.name}.\n\n"
                f"Job Reference: {application.job_ad.ref_code}\n"
                f"Subject: {application.subject.name}\n"
                f"Selected Tutor: {application.full_name}\n"
                f"Schedule: {_subject_schedule_text(enquiry, application.subject)}\n"
                f"{note_line}\n"
                f"Google Meet Link:\n{meeting_link}\n\n"
                "Please keep this permanent link for your child's ongoing online sessions.\n\n"
                "Warm regards,\n"
                "Admissions & Academic Team\n"
                "Giant Strides Online School"
            ),
            recipient=family.parent_email,
        )
    else:
        results["parent_email"] = {"success": False, "error": "No parent email saved."}

    return results


# =============================================================
# TUTOR APPROVAL AND ASSESSMENT NOTIFICATIONS
# =============================================================

def send_approval_notifications(application, channels=None):
    """
    Send tutor assessment approval notifications through the approved channels:

    1. Parent/guardian email
    2. Approved tutor email
    3. Parent/guardian WhatsApp

    The student's permanent Google Meet link is stored in
    application.assessment_link by the approval view.

    Pass channels (for example ["parent_whatsapp"]) to resend only
    selected channels. Pass None to send all three.
    """

    allowed = None if channels is None else set(channels)

    def _selected(key):
        return allowed is None or key in allowed

    enquiry = application.job_ad.enquiry
    family = enquiry.family

    report_link = generate_salted_report_url(application.id)
    details_block = build_application_details_block(application)

    assessment_date = (
        application.assessment_date.strftime("%A, %d %B %Y")
        if application.assessment_date
        else "To be confirmed"
    )

    assessment_time = (
        application.assessment_time.strftime("%I:%M %p")
        if application.assessment_time
        else "To be confirmed"
    )

    meeting_link = application.assessment_link

    # -----------------------------------------------------
    # PARENT/GUARDIAN EMAIL
    # -----------------------------------------------------

    parent_email_subject = (
        f"Tutor Shortlisted for Assessment — {enquiry.child_name} "
        f"({application.subject.name}, Ref: {application.job_ad.ref_code})"
    )

    parent_email_message = (
        f"Dear {family.parent_name},\n\n"
        f"A tutor has been shortlisted for a teaching assessment with "
        f"{enquiry.child_name}.\n\n"
        f"Job Reference: {application.job_ad.ref_code}\n"
        f"Tutor: {application.full_name}\n"
        f"Subject: {application.subject.name}\n"
        f"Class / Year: {enquiry.school_year or 'To be confirmed'}\n"
        f"Weekly Schedule: {_subject_schedule_text(enquiry, application.subject)}\n\n"
        f"Assessment Date: {assessment_date}\n"
        f"Assessment Time: {assessment_time}\n\n"
        f"Google Meet Link:\n{meeting_link}\n\n"
        "Please keep this meeting link for your records. "
        "It is the permanent meeting link associated with your child.\n\n"
        "Kind regards,\n"
        "Admissions & Academic Team\n"
        "Giant Strides Online School"
    )

    # -----------------------------------------------------
    # APPROVED TUTOR EMAIL
    # -----------------------------------------------------

    tutor_email_subject = (
        f"Shortlisted for Assessment — {application.subject.name} "
        f"(Ref: {application.job_ad.ref_code})"
    )

    tutor_email_message = (
        f"Dear {application.full_name},\n\n"
        "Congratulations! Your application has been shortlisted for a "
        "teaching assessment.\n\n"
        f"{details_block}\n"
        "Decision: Shortlisted for Assessment\n"
        f"Student: {enquiry.child_name}\n\n"
        f"Assessment Date: {assessment_date}\n"
        f"Assessment Time: {assessment_time}\n\n"
        f"Google Meet Link:\n{meeting_link}\n\n"
        "Please use this link to join the student's teaching "
        "assessment at the scheduled time.\n\n"
        "After completing the assessment, submit your assessment report "
        f"using the following link:\n{report_link}\n\n"
        "If you have any questions, reply to this email and quote "
        f"{application.application_ref} / {application.job_ad.ref_code}.\n\n"
        "Kind regards,\n"
        "Recruitment & Academic Team\n"
        "Giant Strides Online School"
    )

    # -----------------------------------------------------
    # PARENT/GUARDIAN WHATSAPP
    # -----------------------------------------------------

    parent_whatsapp_message = (
        f"Hello {family.parent_name},\n\n"
        f"A tutor has been approved for {enquiry.child_name}.\n\n"
        f"Tutor: {application.full_name}\n"
        f"Subject: {application.subject.name}\n\n"
        f"Assessment Date: {assessment_date}\n"
        f"Assessment Time: {assessment_time}\n\n"
        f"Google Meet Link:\n{meeting_link}\n\n"
        "Please keep this link for your child's online sessions.\n\n"
        "Regards,\n"
        "Giant Strides Online School"
    )

    # -----------------------------------------------------
    # SEND ONLY THE THREE APPROVED CHANNELS
    # -----------------------------------------------------

    results = {}

    if _selected("parent_email"):
        if family.parent_email:
            results["parent_email"] = send_tutors_email(
                parent_email_subject,
                parent_email_message,
                recipient=family.parent_email,
                application=application,
            )
        else:
            results["parent_email"] = {
                "success": False,
                "error": "No parent email address is saved.",
            }

    if _selected("tutor_email"):
        if application.email:
            results["tutor_email"] = send_tutors_email(
                tutor_email_subject,
                tutor_email_message,
                recipient=application.email,
                application=application,
            )
        else:
            results["tutor_email"] = {
                "success": False,
                "error": "No tutor email address is saved.",
            }

    parent_whatsapp_number = family.phone_normalized

    if _selected("parent_whatsapp"):
        if parent_whatsapp_number:
            results["parent_whatsapp"] = send_whatsapp_message(
                parent_whatsapp_number,
                parent_whatsapp_message,
                application=application,
            )
        else:
            results["parent_whatsapp"] = {
                "success": False,
                "error": "No parent WhatsApp number is saved.",
            }

    return results