# recruitment/management/commands/resend_failed_notifications.py

from django.core.management.base import BaseCommand, CommandError

from recruitment.models import TutorApplication
from recruitment.services import send_approval_notifications


CHANNELS = ("parent_email", "tutor_email", "parent_whatsapp")


class Command(BaseCommand):
    help = (
        "Resend approval notifications for selected tutor applications. "
        "Use --channel to limit to one channel, or all three."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--ids",
            required=True,
            help="Comma separated tutor application IDs, e.g. 115,112,110,108",
        )
        parser.add_argument(
            "--channel",
            default="parent_whatsapp",
            choices=CHANNELS + ("all",),
            help="Channel to resend. Default: parent_whatsapp.",
        )

    def handle(self, *args, **options):
        try:
            ids = [
                int(value.strip())
                for value in options["ids"].split(",")
                if value.strip()
            ]
        except ValueError:
            raise CommandError("--ids must be a comma separated list of numbers.")

        if not ids:
            raise CommandError("No application IDs given.")

        channel = options["channel"]
        channels = list(CHANNELS) if channel == "all" else [channel]

        applications = (
            TutorApplication.objects
            .select_related(
                "job_ad",
                "job_ad__enquiry",
                "job_ad__enquiry__family",
                "subject",
            )
            .filter(pk__in=ids)
        )

        found = {application.pk: application for application in applications}

        for application_id in ids:
            application = found.get(application_id)

            if application is None:
                self.stdout.write(
                    self.style.WARNING(
                        f"Application {application_id}: not found. Skipped."
                    )
                )
                continue

            if not application.is_approved:
                self.stdout.write(
                    self.style.WARNING(
                        f"Application {application_id}: not approved. Skipped."
                    )
                )
                continue

            results = send_approval_notifications(
                application,
                channels=channels,
            )

            for name, result in results.items():
                if result.get("success"):
                    self.stdout.write(
                        self.style.SUCCESS(
                            f"Application {application_id} ({name}): sent."
                        )
                    )
                else:
                    self.stdout.write(
                        self.style.ERROR(
                            f"Application {application_id} ({name}): failed - "
                            f"{result.get('error')}"
                        )
                    )
