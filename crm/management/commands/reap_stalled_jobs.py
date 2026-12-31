"""Marks background jobs that have shown no sign of life as failed (audit KM-029). Never re-runs anything.

    python manage.py reap_stalled_jobs                 # default: no progress for CRM_JOB_REAP_MINUTES (60)
    python manage.py reap_stalled_jobs --minutes 30
    python manage.py reap_stalled_jobs --dry-run
"""
from django.core.management.base import BaseCommand

from crm import deferred, jobs
from tenancy.commands import platform_command


@platform_command
class Command(BaseCommand):
    help = "Mark queued/running background jobs with no progress for N minutes as failed."

    def add_arguments(self, parser):
        parser.add_argument("--minutes", type=int, default=None, help="Silence threshold (default CRM_JOB_REAP_MINUTES).")
        parser.add_argument("--dry-run", action="store_true", help="Only report how many jobs would be marked failed.")

    def handle(self, *args, **opts):
        seconds = opts["minutes"] * 60 if opts["minutes"] is not None else None
        if not opts["dry_run"]:
            requeued, failed = deferred.recover_stuck()
            purged = deferred.purge_expired()
            self.stdout.write(f"deferred exports: {requeued} re-queued, {failed} stopped, {purged} expired file(s) purged.")
        n = jobs.reap_stalled(older_than_seconds=seconds, dry_run=opts["dry_run"])
        verb = "would be marked failed" if opts["dry_run"] else "marked failed"
        self.stdout.write(f"{n} stalled job(s) {verb}.")
