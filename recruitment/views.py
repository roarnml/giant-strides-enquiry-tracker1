
# recruitment/views.py

import logging

from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required, user_passes_test
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.core import signing
from django.core.mail import EmailMessage
from django.http import HttpResponse
from django.db import IntegrityError, transaction
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_time

from tracker.models import Enquiry
from tracker.google_meet_service import (
    get_or_create_student_meeting,
    MeetingGenerationError,
)

from .models import (
    JobAd,
    TutorApplication,
    AssessmentReport,
    FilledSubject,
    NotificationLog,
)
from .forms import TutorApplicationForm
from .utils import decode_apply_token, decode_report_token
from .services import (
    DEFAULT_TUTOR_HOURLY_RATE_NGN,
    REJECTION_REASON_LABELS,
    REJECTION_REASON_PRESETS,
    attach_tutor_workload,
    send_approval_notifications,
    send_final_selection_notifications,
    send_post_assessment_not_selected_email,
    send_rejection_email,
    send_tutors_email,
    record_notification,
)
from .doc_generator import (
    generate_student_report_docx,
    generate_student_report_pdf,
    build_report_filename,
    get_report_date,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------
# 1. DASHBOARD: SUCCESSFULLY SENT ADS
# ---------------------------------------------------------

@login_required
def ads_sent_view(request):
    ads = (
        JobAd.objects
        .filter(status="sent")
        .select_related("enquiry", "enquiry__family")
        .prefetch_related(
            "enquiry__subjects",
            "applications",
        )
        .order_by("-last_sent_at", "-created_at")
    )

    return render(
        request,
        "recruitment/ads_sent.html",
        {"ads": ads},
    )


# ---------------------------------------------------------
# 2. DASHBOARD: ADS WITH TUTOR APPLICATIONS
# ---------------------------------------------------------

@login_required
def ads_responded_view(request):
    ads = list(
        JobAd.objects
        .filter(applications__isnull=False)
        .distinct()
        .select_related("enquiry", "enquiry__family")
        .prefetch_related(
            "applications__subject",
            "applications__report",
            "enquiry__subjects",
            "filled_subjects",
        )
        .order_by("-created_at")
    )

    all_apps = []
    for ad in ads:
        ad.filled_subject_ids = {
            fs.subject_id for fs in ad.filled_subjects.all() if fs.is_filled
        }
        ad_apps = list(ad.applications.all())
        ad.prefetched_apps = ad_apps
        all_apps.extend(ad_apps)

    attach_tutor_workload(all_apps)

    return render(
        request,
        "recruitment/ads_responded.html",
        {
            "ads": ads,
            "rejection_reason_presets": REJECTION_REASON_PRESETS,
        },
    )


# ---------------------------------------------------------
# 3. DASHBOARD: REVERSED ADS
# ---------------------------------------------------------

@login_required
def ads_reversed_view(request):
    ads = (
        JobAd.objects
        .filter(status="reversed")
        .select_related("enquiry", "enquiry__family")
        .prefetch_related(
            "enquiry__subjects",
            "applications",
        )
        .order_by("-reversed_at", "-created_at")
    )

    return render(
        request,
        "recruitment/ads_reversed.html",
        {"ads": ads},
    )


# ---------------------------------------------------------
# 4. APPROVE TUTOR AND SCHEDULE ASSESSMENT
# ---------------------------------------------------------

@login_required
@require_POST
def approve_tutor_view(request, application_id):
    application = get_object_or_404(
        TutorApplication.objects.select_related(
            "job_ad",
            "job_ad__enquiry",
            "subject",
        ),
        id=application_id,
        job_ad__status="sent",
    )

    if application.is_rejected:
        messages.error(request, "A rejected tutor application cannot be approved.")
        return redirect("recruitment:ads_responded")

    enquiry = application.job_ad.enquiry
    date_value = request.POST.get("assessment_date", "")
    time_value = request.POST.get("assessment_time", "")
    assessment_date = (
        parse_date(date_value)
        if date_value
        else enquiry.preferred_assessment_date
    )
    assessment_time = (
        parse_time(time_value)
        if time_value
        else enquiry.preferred_assessment_time
    )

    if not assessment_date or not assessment_time:
        messages.error(
            request,
            "Please provide a valid assessment date and time.",
        )
        return redirect("recruitment:ads_responded")

    if application.is_approved:
        messages.warning(
            request,
            "This tutor has already been approved.",
        )
        return redirect("recruitment:ads_responded")

    # Generate or retrieve the student's permanent Google Meet link.
    # This happens before approval so a Meet failure cannot result
    # in an approved tutor without a valid meeting link.
    try:
        meeting = get_or_create_student_meeting(enquiry)

    except MeetingGenerationError as exc:
        messages.error(
            request,
            (
                "Tutor approval was not completed because the student's "
                f"Google Meet link could not be prepared: {exc}"
            ),
        )
        return redirect("recruitment:ads_responded")

    except Exception:
        logger.exception(
            "Unexpected error while preparing Google Meet link for "
            "tutor application %s (enquiry %s).",
            application.pk,
            enquiry.pk,
        )
        messages.error(
            request,
            (
                "Tutor approval was not completed because an unexpected "
                "error occurred while preparing the Google Meet link. "
                "Please check the application logs."
            ),
        )
        return redirect("recruitment:ads_responded")

    assessment_link = meeting.meet_url

    if not assessment_link:
        messages.error(
            request,
            "The student's Google Meet link is not available yet. "
            "Please try again shortly.",
        )
        return redirect("recruitment:ads_responded")

    try:
        with transaction.atomic():
            application.is_approved = True
            application.assessment_date = assessment_date
            application.assessment_time = assessment_time
            application.assessment_link = assessment_link

            application.save(
                update_fields=[
                    "is_approved",
                    "assessment_date",
                    "assessment_time",
                    "assessment_link",
                ]
            )

            enquiry.assessment_date = assessment_date
            enquiry.assessment_time = assessment_time

            enquiry.save(
                update_fields=[
                    "assessment_date",
                    "assessment_time",
                ]
            )

        # Notifications happen after the database transaction.
        # A notification failure must not undo the saved approval.
        try:
            notification_results = send_approval_notifications(
                application
            )

            failed_channels = [
                channel
                for channel, result in notification_results.items()
                if not result.get("success", False)
            ]

        except Exception:
            logger.exception(
                "Unexpected error in approval notification workflow for "
                "tutor application %s (enquiry %s).",
                application.pk,
                enquiry.pk,
            )
            messages.warning(
                request,
                "Tutor approval was saved, but the notification workflow "
                "encountered an unexpected error. Check the application logs.",
            )
        else:
            if failed_channels:
                logger.warning(
                    "One or more approval notifications failed for "
                    "tutor application %s (enquiry %s). Failed channels: %s. "
                    "Results: %s",
                    application.pk,
                    enquiry.pk,
                    ", ".join(failed_channels),
                    notification_results,
                )
                messages.warning(
                    request,
                    (
                        f"{application.full_name} was approved, and the "
                        "student's Google Meet link was saved. However, "
                        "one or more notifications could not be sent. "
                        f"Check these channels: {', '.join(failed_channels)}."
                    ),
                )
            else:
                messages.success(
                    request,
                    (
                        f"{application.full_name} approved for "
                        f"{application.subject.name}. Notifications processed."
                    ),
                )

    except IntegrityError:
        logger.exception(
            "IntegrityError while approving tutor application %s.",
            application.pk,
        )
        messages.error(
            request,
            "Could not save tutor approval due to a database constraint. "
            "Please check the application logs.",
        )

    return redirect("recruitment:ads_responded")


def _resolve_rejection_reason(post_data):
    preset_key = (post_data.get("reason_preset") or "").strip()
    custom_note = (post_data.get("reason_custom") or "").strip()

    if not preset_key:
        return ""
    if preset_key == "other":
        return custom_note
    preset_label = REJECTION_REASON_LABELS.get(preset_key, "")
    if not preset_label:
        return ""
    if custom_note:
        return f"{preset_label} — {custom_note}"
    return preset_label


@login_required
@require_POST
def reject_tutor_view(request, application_id):
    reason = _resolve_rejection_reason(request.POST)
    if not reason:
        messages.error(
            request,
            "Please select a rejection reason (and provide a note if selecting 'Other').",
        )
        return redirect("recruitment:ads_responded")

    with transaction.atomic():
        application = get_object_or_404(
            TutorApplication.objects.select_for_update().select_related(
                "job_ad",
                "job_ad__enquiry",
                "job_ad__enquiry__family",
                "subject",
            ),
            id=application_id,
        )
        if application.is_selected:
            messages.error(
                request,
                "A selected final tutor cannot be rejected. Reopen the position first.",
            )
            return redirect("recruitment:ads_responded")
        if application.is_rejected:
            messages.info(request, "This tutor has already been rejected.")
            return redirect("recruitment:ads_responded")

        application.is_rejected = True
        application.rejected_at = timezone.now()
        application.rejection_reason = reason
        application.save(
            update_fields=("is_rejected", "rejected_at", "rejection_reason")
        )

    result = send_rejection_email(application, reason)
    if not result.get("success", False):
        cleared = TutorApplication.objects.filter(
            pk=application.pk,
            is_rejected=True,
            is_selected=False,
        ).update(is_rejected=False, rejected_at=None, rejection_reason="")
        logger.error(
            "Rejection email failed for tutor application %s; "
            "rejection state restored: %s. Result: %s",
            application.pk,
            bool(cleared),
            result,
        )
        messages.error(
            request,
            "The rejection email could not be sent; this application remains available. "
            "Check the email configuration and try again.",
        )
        return redirect("recruitment:ads_responded")

    messages.success(
        request,
        f"Rejection email sent to {application.email} ({application.application_ref}).",
    )
    return redirect("recruitment:ads_responded")


# ---------------------------------------------------------
# 4B. DASHBOARD: POST-ASSESSMENT TUTOR SELECTION
# ---------------------------------------------------------

@login_required
def tutor_selection_view(request):
    ads = list(
        JobAd.objects
        .filter(applications__is_approved=True)
        .distinct()
        .select_related("enquiry", "enquiry__family")
        .prefetch_related(
            "enquiry__subjects",
            "applications__subject",
            "applications__report",
            "filled_subjects__selected_application",
        )
        .order_by("-created_at")
    )

    all_apps = []
    for ad in ads:
        filled_map = {fs.subject_id: fs for fs in ad.filled_subjects.all()}
        subject_groups = []
        for subject in ad.enquiry.subjects.all():
            candidates = [
                app
                for app in ad.applications.all()
                if app.subject_id == subject.pk and app.is_approved
            ]
            if not candidates and subject.pk not in filled_map:
                continue
            candidates.sort(
                key=lambda a: (
                    not a.is_selected,
                    a.is_rejected,
                    not hasattr(a, "report"),
                    a.applied_at,
                )
            )
            all_apps.extend(candidates)
            fill_record = filled_map.get(subject.pk)
            subject_groups.append(
                {
                    "subject": subject,
                    "candidates": candidates,
                    "is_filled": bool(fill_record and fill_record.is_filled),
                    "fill_record": fill_record,
                }
            )
        ad.selection_groups = subject_groups

    attach_tutor_workload(all_apps)

    return render(
        request,
        "recruitment/tutor_selection.html",
        {"ads": [ad for ad in ads if ad.selection_groups]},
    )


@login_required
@require_POST
def select_tutor_view(request, application_id):
    selection_notes = (request.POST.get("selection_notes") or "").strip()
    not_selected_reason = (
        request.POST.get("not_selected_reason") or ""
    ).strip() or "Another candidate was selected after the teaching assessment."

    with transaction.atomic():
        application = get_object_or_404(
            TutorApplication.objects.select_for_update().select_related(
                "job_ad",
                "job_ad__enquiry",
                "job_ad__enquiry__family",
                "subject",
            ),
            id=application_id,
            is_approved=True,
        )
        if application.is_rejected:
            messages.error(request, "A rejected tutor cannot be selected.")
            return redirect("recruitment:tutor_selection")

        job_ad = application.job_ad
        enquiry = job_ad.enquiry

        # Unselect any previously selected tutor for the same subject.
        TutorApplication.objects.filter(
            job_ad=job_ad,
            subject=application.subject,
            is_selected=True,
        ).exclude(pk=application.pk).update(is_selected=False, selected_at=None)

        application.is_selected = True
        application.selected_at = timezone.now()
        application.selection_notes = selection_notes
        application.save(
            update_fields=("is_selected", "selected_at", "selection_notes")
        )

        FilledSubject.objects.update_or_create(
            job_ad=job_ad,
            subject=application.subject,
            defaults={
                "is_filled": True,
                "selected_application": application,
                "filled_at": timezone.now(),
            },
        )

        # Keep Enquiry.tutor readable with assigned tutor names.
        selected_names = list(
            TutorApplication.objects.filter(
                job_ad=job_ad,
                is_selected=True,
            ).values_list("full_name", flat=True).distinct()
        )
        if selected_names:
            enquiry.tutor = ", ".join(selected_names)[:150]
            enquiry.save(update_fields=("tutor",))

        other_candidates = list(
            TutorApplication.objects.select_related(
                "job_ad",
                "job_ad__enquiry",
                "job_ad__enquiry__family",
                "subject",
            ).filter(
                job_ad=job_ad,
                subject=application.subject,
                is_approved=True,
                is_selected=False,
                is_rejected=False,
            )
        )
        for other in other_candidates:
            other.is_rejected = True
            other.rejected_at = timezone.now()
            other.rejection_reason = not_selected_reason
            other.save(
                update_fields=("is_rejected", "rejected_at", "rejection_reason")
            )

    notification_results = send_final_selection_notifications(
        application,
        notes=selection_notes,
    )
    failed_channels = [
        ch for ch, res in notification_results.items() if not res.get("success", False)
    ]

    other_email_failures = 0
    for other in other_candidates:
        if other.email:
            res = send_post_assessment_not_selected_email(other, not_selected_reason)
            if not res.get("success", False):
                other_email_failures += 1
                logger.warning(
                    "Post-assessment update email failed for %s (%s): %s",
                    other.application_ref,
                    other.email,
                    res,
                )

    if failed_channels or other_email_failures:
        logger.warning(
            "Final selection notification issues for %s. Failed: %s; unselected email failures: %s",
            application.application_ref,
            failed_channels,
            other_email_failures,
        )
        messages.warning(
            request,
            (
                f"{application.full_name} selected for {application.subject.name} and "
                "the position is now marked Filled. Some notifications could not be sent — "
                "check the application logs."
            ),
        )
    else:
        messages.success(
            request,
            (
                f"{application.full_name} selected for {application.subject.name}. "
                f"Position marked Filled and {len(other_candidates)} other candidate(s) notified."
            ),
        )

    return redirect("recruitment:tutor_selection")


@login_required
@require_POST
def reopen_position_view(request, job_ad_id, subject_id):
    job_ad = get_object_or_404(JobAd, id=job_ad_id)
    with transaction.atomic():
        fill_record = FilledSubject.objects.filter(
            job_ad=job_ad,
            subject_id=subject_id,
        ).first()
        if fill_record:
            if fill_record.selected_application_id:
                TutorApplication.objects.filter(
                    pk=fill_record.selected_application_id
                ).update(is_selected=False, selected_at=None)
            fill_record.is_filled = False
            fill_record.selected_application = None
            fill_record.filled_at = None
            fill_record.save(
                update_fields=("is_filled", "selected_application", "filled_at", "updated_at")
            )

    messages.success(
        request,
        f"Position reopened for {job_ad.ref_code}. It is accepting selections and applications again.",
    )
    next_url = request.POST.get("next") or "recruitment:tutor_selection"
    if next_url in {"recruitment:tutor_selection", "recruitment:ads_responded"}:
        return redirect(next_url)
    return redirect("recruitment:tutor_selection")


@login_required
@require_POST
def mark_position_filled_view(request, job_ad_id, subject_id):
    job_ad = get_object_or_404(JobAd, id=job_ad_id)
    subject = get_object_or_404(job_ad.enquiry.subjects, id=subject_id)
    FilledSubject.objects.update_or_create(
        job_ad=job_ad,
        subject=subject,
        defaults={
            "is_filled": True,
            "filled_at": timezone.now(),
        },
    )
    messages.success(
        request,
        f"{subject.name} ({job_ad.ref_code}) marked as Filled.",
    )
    next_url = request.POST.get("next") or "recruitment:tutor_selection"
    if next_url in {"recruitment:tutor_selection", "recruitment:ads_responded"}:
        return redirect(next_url)
    return redirect("recruitment:tutor_selection")


# ---------------------------------------------------------
# 5. PUBLIC: TUTOR APPLICATION FORM
# ---------------------------------------------------------

def tutor_apply(request, token):
    try:
        data = decode_apply_token(token)
        job_ad = get_object_or_404(
            JobAd,
            id=data["job_ad_id"],
        )

    except (signing.BadSignature, signing.SignatureExpired):
        return render(
            request,
            "recruitment/link_expired.html",
            {
                "reason": (
                    "This application link is invalid or has expired."
                )
            },
        )

    # Only successfully dispatched adverts accept applications.
    if job_ad.status != "sent":
        return render(
            request,
            "recruitment/link_expired.html",
            {
                "reason": (
                    "This recruitment advertisement is no longer accepting "
                    "applications."
                )
            },
        )

    available_subjects = job_ad.get_unassigned_subjects()
    application_form = TutorApplicationForm(
        subject_queryset=available_subjects,
    )

    if request.method == "POST":
        application_form = TutorApplicationForm(
            request.POST,
            request.FILES,
            subject_queryset=available_subjects,
        )
        if application_form.is_valid():
            application = application_form.save(commit=False)
            application.job_ad = job_ad
            application.save()

            return render(
                request,
                "recruitment/apply_success.html",
                {
                    "job_ad": job_ad,
                    "subject": application.subject,
                },
            )

    tutor_hourly_rate_ngn = (
        job_ad.enquiry.tutor_hourly_rate_ngn or DEFAULT_TUTOR_HOURLY_RATE_NGN
    )

    return render(
        request,
        "recruitment/tutor_apply.html",
        {
            "job_ad": job_ad,
            "available_subjects": available_subjects,
            "form": application_form,
            "tutor_hourly_rate_ngn": f"{tutor_hourly_rate_ngn:,}",
        },
    )


# ---------------------------------------------------------
# 6. PUBLIC: POST-ASSESSMENT REPORT FORM
# ---------------------------------------------------------

def submit_report(request, token):
    try:
        data = decode_report_token(token)

        application = get_object_or_404(
            TutorApplication,
            id=data["application_id"],
            is_approved=True,
        )

    except (signing.BadSignature, signing.SignatureExpired):
        return render(
            request,
            "recruitment/link_expired.html",
            {
                "reason": (
                    "This report submission link is invalid or expired."
                )
            },
        )

    if hasattr(application, "report"):
        return render(
            request,
            "recruitment/report_success.html",
            {
                "application": application,
                "already_submitted": True,
            },
        )

    if request.method == "POST":
        AssessmentReport.objects.create(
            application=application,
            current_level=request.POST.get("current_level"),
            academic_strengths=request.POST.get(
                "academic_strengths"
            ),
            areas_for_improvement=request.POST.get(
                "areas_for_improvement"
            ),
            recommendations=request.POST.get(
                "recommendations"
            ),
        )

        return render(
            request,
            "recruitment/report_success.html",
            {"application": application},
        )

    return render(
        request,
        "recruitment/submit_report.html",
        {"application": application},
    )


# ---------------------------------------------------------
# 7. DASHBOARD: FULL STUDENT DETAIL
# ---------------------------------------------------------

@login_required
def student_full_detail(request, enquiry_id):
    enquiry = get_object_or_404(
        Enquiry.objects
        .select_related("family")
        .prefetch_related("subjects", "history"),
        id=enquiry_id,
    )

    job_ad = getattr(enquiry, "job_ad", None)

    approved_apps = (
        job_ad.applications
        .filter(is_approved=True)
        .select_related("subject", "report")
        if job_ad
        else []
    )

    return render(
        request,
        "recruitment/student_full_detail.html",
        {
            "enquiry": enquiry,
            "job_ad": job_ad,
            "approved_apps": approved_apps,
        },
    )


# ---------------------------------------------------------
# 8. DASHBOARD: STUDENT REPORTS
# ---------------------------------------------------------

@login_required
def student_reports_view(request):
    ads_with_reports = (
        JobAd.objects
        .filter(applications__report__isnull=False)
        .distinct()
        .select_related("enquiry", "enquiry__family")
        .prefetch_related(
            "applications__subject",
            "applications__report",
        )
    )

    return render(
        request,
        "recruitment/student_reports.html",
        {"ads": ads_with_reports},
    )



@user_passes_test(
    lambda user: user.is_authenticated and user.is_active and user.is_staff
)
def download_report_docx(request, enquiry_id):
    """Admin-only Word download of a student's assessment report."""
    enquiry = get_object_or_404(
        Enquiry.objects.select_related("family"),
        id=enquiry_id,
    )

    report_date = get_report_date()

    docx_buffer = generate_student_report_docx(
        enquiry,
        report_date=report_date,
    )

    filename = build_report_filename(
        enquiry,
        "docx",
        report_date=report_date,
    )

    response = HttpResponse(
        docx_buffer.getvalue(),
        content_type=(
            "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document"
        ),
    )

    response["Content-Disposition"] = (
        f'attachment; filename="{filename}"'
    )

    return response


@user_passes_test(
    lambda user: user.is_authenticated and user.is_active and user.is_staff
)
def email_report_docx(request, enquiry_id):
    """Email the parent/guardian a PDF copy of the assessment report."""
    enquiry = get_object_or_404(
        Enquiry.objects.select_related("family"),
        id=enquiry_id,
    )

    if not enquiry.family.parent_email:
        messages.error(
            request,
            "No parent email address is saved for this family.",
        )
        return redirect("recruitment:student_reports")

    report_date = get_report_date()

    pdf_buffer = generate_student_report_pdf(
        enquiry,
        report_date=report_date,
    )

    filename = build_report_filename(
        enquiry,
        "pdf",
        report_date=report_date,
    )

    email = EmailMessage(
        subject=(
            f"Comprehensive Academic Assessment Report - "
            f"{enquiry.child_name}"
        ),
        body=(
            f"Dear {enquiry.family.parent_name},\n\n"
            f"Please find attached the comprehensive academic "
            f"assessment report for {enquiry.child_name}.\n\n"
            f"Student Reference: {enquiry.reference or f'GS-{enquiry.pk:04d}'}\n"
            f"Report Date: {report_date.strftime('%d %B %Y')}\n\n"
            "The attached document is in PDF format for easy viewing "
            "and record keeping.\n\n"
            "Warm regards,\n"
            "Admissions & Academic Team\n"
            "Giant Strides Online School"
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[enquiry.family.parent_email],
    )

    email.attach(
        filename,
        pdf_buffer.getvalue(),
        "application/pdf",
    )

    result = None
    try:
        email.send(fail_silently=False)
    except Exception:
        logger.exception("Report PDF email failed for enquiry %s.", enquiry.pk)
        result = {
            "success": False,
            "provider": "django_email",
            "status": "failed",
            "error": "Email dispatch failed.",
        }
        record_notification(
            channel="email",
            recipient=enquiry.family.parent_email,
            result=result,
            subject=email.subject,
            message=email.body,
            enquiry=enquiry,
        )
        messages.error(
            request,
            "The assessment report email could not be sent. "
            "Check the notification log for details.",
        )
        return redirect("recruitment:student_reports")

    record_notification(
        channel="email",
        recipient=enquiry.family.parent_email,
        result={
            "success": True,
            "provider": "django_email",
            "status": "accepted_by_backend",
        },
        subject=email.subject,
        message=email.body,
        enquiry=enquiry,
    )

    messages.success(
        request,
        f"PDF assessment report emailed to "
        f"{enquiry.family.parent_email}.",
    )

    return redirect("recruitment:student_reports")


# ---------------------------------------------------------
# 9. DASHBOARD: NOTIFICATION LOG
# ---------------------------------------------------------

@login_required
def notification_log_view(request):
    logs = NotificationLog.objects.select_related(
        "application",
        "job_ad",
        "enquiry",
    )

    channel = (request.GET.get("channel") or "").strip()
    status = (request.GET.get("status") or "").strip()

    if channel in ("email", "whatsapp", "telegram"):
        logs = logs.filter(channel=channel)
    else:
        channel = ""

    if status == "success":
        logs = logs.filter(success=True)
    elif status == "failed":
        logs = logs.filter(success=False)
    else:
        status = ""

    filtered = logs
    total_count = filtered.count()
    success_count = filtered.filter(success=True).count()
    failed_count = filtered.filter(success=False).count()

    email_success = filtered.filter(
        channel="email", success=True
    ).count()
    whatsapp_success = filtered.filter(
        channel="whatsapp", success=True
    ).count()
    telegram_success = filtered.filter(
        channel="telegram", success=True
    ).count()

    return render(
        request,
        "recruitment/notification_log.html",
        {
            "logs": filtered[:300],
            "total_count": total_count,
            "success_count": success_count,
            "failed_count": failed_count,
            "email_success": email_success,
            "whatsapp_success": whatsapp_success,
            "telegram_success": telegram_success,
            "selected_channel": channel,
            "selected_status": status,
        },
    )
