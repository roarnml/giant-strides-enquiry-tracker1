
# recruitment/urls.py

from django.urls import path
from . import views

app_name = "recruitment"

urlpatterns = [
    path(
        "ads-sent/",
        views.ads_sent_view,
        name="ads_sent",
    ),

    path(
        "ads-responded/",
        views.ads_responded_view,
        name="ads_responded",
    ),

    path(
        "ads-reversed/",
        views.ads_reversed_view,
        name="ads_reversed",
    ),

    path(
        "approve-tutor/<int:application_id>/",
        views.approve_tutor_view,
        name="approve_tutor",
    ),
    path(
        "reject-tutor/<int:application_id>/",
        views.reject_tutor_view,
        name="reject_tutor",
    ),

    path(
        "tutor-selection/",
        views.tutor_selection_view,
        name="tutor_selection",
    ),
    path(
        "select-tutor/<int:application_id>/",
        views.select_tutor_view,
        name="select_tutor",
    ),
    path(
        "reopen-position/<int:job_ad_id>/<int:subject_id>/",
        views.reopen_position_view,
        name="reopen_position",
    ),
    path(
        "mark-filled/<int:job_ad_id>/<int:subject_id>/",
        views.mark_position_filled_view,
        name="mark_position_filled",
    ),

    path(
        "student-reports/",
        views.student_reports_view,
        name="student_reports",
    ),

    path(
        "student-detail/<int:enquiry_id>/",
        views.student_full_detail,
        name="student_full_detail",
    ),

    path(
        "report-download/<int:enquiry_id>/",
        views.download_report_docx,
        name="download_report_docx",
    ),

    path(
        "report-email/<int:enquiry_id>/",
        views.email_report_docx,
        name="email_report_docx",
    ),

    path(
        "notifications/",
        views.notification_log_view,
        name="notification_log",
    ),

    path(
        "apply/<str:token>/",
        views.tutor_apply,
        name="tutor_apply",
    ),

    path(
        "report/<str:token>/",
        views.submit_report,
        name="submit_report",
    ),
]
