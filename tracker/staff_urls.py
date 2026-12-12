from django.urls import path

from . import staff_views

app_name = "staff"

urlpatterns = [
    path("login/", staff_views.StaffLoginView.as_view(), name="staff_login"),
    path("logout/", staff_views.staff_logout, name="staff_logout"),
    path("report/", staff_views.staff_report, name="staff_report"),
    path(
        "subject-requests/",
        staff_views.staff_subject_requests,
        name="subject_requests",
    ),
    path(
        "subject-requests/<int:pk>/<str:action>/",
        staff_views.staff_subject_request_action,
        name="subject_request_action",
    ),
    path("users/", staff_views.staff_users, name="staff_users"),
    path("users/create/", staff_views.staff_user_create, name="staff_user_create"),
    path("users/<int:pk>/edit/", staff_views.staff_user_edit, name="staff_user_edit"),
    path("download/", staff_views.staff_download, name="staff_download"),
    path(
        "download/everything/",
        staff_views.staff_download_everything,
        name="staff_download_everything",
    ),
    path(
        "<int:pk>/panel/",
        staff_views.staff_enquiry_panel,
        name="staff_enquiry_panel",
    ),
    path("", staff_views.staff_list, name="staff_list"),
    path("<int:pk>/", staff_views.staff_detail, name="staff_detail"),
]
