"""
Delete call recordings that have passed their retention date (run daily from cron / a Render cron job).

    python manage.py purge_call_recordings            # delete expired recordings (object + marks the row deleted; audited)
    python manage.py purge_call_recordings --dry-run  # only count them
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from crm.models import CallRecording
from crm.smartcalls import recordings
from tenancy.commands import per_organization


@per_organization
class Command(BaseCommand):
    help = "Delete call recordings past their retention date."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **o):
        if o["dry_run"]:
            n = CallRecording.objects.filter(status=CallRecording.STATUS_STORED, retention_until__lt=timezone.now()).count()
            self.stdout.write(f"{n} recording(s) are past retention.")
            return
        self.stdout.write(f"Deleted {recordings.purge_expired()} expired recording(s).")
