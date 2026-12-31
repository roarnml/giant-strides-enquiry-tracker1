
# recruitment/models.py

from django.db import models
from django.utils import timezone

from tracker.models import Enquiry, Subject


class JobAd(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending Dispatch"),
        ("sent", "Successfully Dispatched"),
        ("reversed", "Dispatch Reversed"),
    ]

    enquiry = models.OneToOneField(
        Enquiry,
        on_delete=models.CASCADE,
        related_name="job_ad",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    # Time of the last successful dispatch.
    last_sent_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    reminder_sent = models.BooleanField(default=False)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="pending",
        db_index=True,
    )

    reversed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    reversal_reason = models.TextField(blank=True)

    @property
    def ref_code(self):
        return self.enquiry.reference or f"GS-{self.enquiry.pk:04d}"

    def get_filled_subject_ids(self):
        return set(
            self.filled_subjects.filter(is_filled=True).values_list(
                "subject_id",
                flat=True,
            )
        )

    def get_unassigned_subjects(self):
        filled_subject_ids = self.filled_subjects.filter(
            is_filled=True
        ).values_list("subject_id", flat=True)

        return self.enquiry.subjects.exclude(
            id__in=filled_subject_ids
        )

    @property
    def is_active(self):
        return self.status == "sent"

    def mark_as_sent(self):
        self.status = "sent"
        self.last_sent_at = timezone.now()
        self.reversed_at = None
        self.reversal_reason = ""

        self.save(
            update_fields=[
                "status",
                "last_sent_at",
                "reversed_at",
                "reversal_reason",
            ]
        )

    def mark_as_reversed(self, reason):
        self.status = "reversed"
        self.reversed_at = timezone.now()
        self.reversal_reason = reason

        self.save(
            update_fields=[
                "status",
                "reversed_at",
                "reversal_reason",
            ]
        )

    def __str__(self):
        return f"{self.ref_code} - {self.enquiry.child_name}"


class TutorApplication(models.Model):
    job_ad = models.ForeignKey(
        JobAd,
        on_delete=models.CASCADE,
        related_name="applications",
    )

    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
    )

    full_name = models.CharField(max_length=150)
    email = models.EmailField()
    whatsapp_number = models.CharField(max_length=30)
    years_of_experience = models.PositiveIntegerField()

    demo_video = models.URLField(
        help_text="Link to Google Drive / YouTube demo video"
    )

    cv = models.FileField(upload_to="tutor_cvs/", blank=True)
    cv_link = models.URLField(null=True, blank=True)

    is_approved = models.BooleanField(default=False)
    is_selected = models.BooleanField(default=False)
    selected_at = models.DateTimeField(null=True, blank=True)
    selection_notes = models.TextField(blank=True)
    is_rejected = models.BooleanField(default=False)
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)

    assessment_date = models.DateField(
        null=True,
        blank=True,
    )

    assessment_time = models.TimeField(
        null=True,
        blank=True,
    )

    assessment_link = models.URLField(blank=True)

    applied_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-applied_at",)

    @property
    def application_ref(self):
        return f"APP-{self.pk:04d}" if self.pk else "APP-NEW"

    def __str__(self):
        return (
            f"{self.full_name} -> {self.subject.name} "
            f"({self.job_ad.ref_code})"
        )


class FilledSubject(models.Model):
    job_ad = models.ForeignKey(
        JobAd,
        on_delete=models.CASCADE,
        related_name="filled_subjects",
    )
    subject = models.ForeignKey(
        Subject,
        on_delete=models.CASCADE,
    )
    is_filled = models.BooleanField(default=False)
    selected_application = models.OneToOneField(
        TutorApplication,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="filled_position",
    )
    filled_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["job_ad", "subject"],
                name="unique_filled_subject_per_ad",
            )
        ]

    def __str__(self):
        state = "Filled" if self.is_filled else "Open"
        return f"{self.job_ad.ref_code} - {self.subject.name} ({state})"


class AssessmentReport(models.Model):
    application = models.OneToOneField(
        TutorApplication,
        on_delete=models.CASCADE,
        related_name="report",
    )

    current_level = models.TextField()
    academic_strengths = models.TextField()
    areas_for_improvement = models.TextField()
    recommendations = models.TextField()

    submitted_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return (
            f"Report: {self.application.job_ad.enquiry.child_name} "
            f"- {self.application.subject.name}"
        )


class NotificationLog(models.Model):
    """Record of every email, WhatsApp message and Telegram message sent."""

    CHANNEL_EMAIL = "email"
    CHANNEL_WHATSAPP = "whatsapp"
    CHANNEL_TELEGRAM = "telegram"

    CHANNEL_CHOICES = [
        (CHANNEL_EMAIL, "Email"),
        (CHANNEL_WHATSAPP, "WhatsApp"),
        (CHANNEL_TELEGRAM, "Telegram"),
    ]

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    channel = models.CharField(
        max_length=20,
        choices=CHANNEL_CHOICES,
        db_index=True,
    )
    provider = models.CharField(max_length=50, blank=True)
    recipient = models.CharField(max_length=255, blank=True)
    subject = models.CharField(max_length=255, blank=True)
    message_preview = models.TextField(blank=True)
    success = models.BooleanField(default=False, db_index=True)
    status = models.CharField(max_length=50, blank=True)
    message_id = models.CharField(max_length=255, blank=True)
    error = models.TextField(blank=True)

    application = models.ForeignKey(
        TutorApplication,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notification_logs",
    )
    job_ad = models.ForeignKey(
        JobAd,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="notification_logs",
    )
    enquiry = models.ForeignKey(
        Enquiry,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="recruitment_notification_logs",
    )

    class Meta:
        ordering = ("-created_at",)

    def __str__(self):
        state = "Sent" if self.success else "Failed"
        return f"{state} {self.channel} -> {self.recipient} ({self.created_at:%Y-%m-%d %H:%M})"
