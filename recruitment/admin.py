from django.contrib import admin

from .models import NotificationLog


@admin.register(NotificationLog)
class NotificationLogAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "channel",
        "recipient",
        "subject",
        "success",
        "status",
        "provider",
    )
    list_filter = ("channel", "success", "status", "provider", "created_at")
    search_fields = ("recipient", "subject", "error", "message_id")
    date_hierarchy = "created_at"
    list_select_related = ("application", "job_ad", "enquiry")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
