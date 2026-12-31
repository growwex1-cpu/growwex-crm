"""
Durable worker for bulk jobs (audit KM-029). Only needed when settings.CRM_JOBS_MODE == "worker"; in the default
"thread" mode jobs run in the web process exactly as before.

    python manage.py run_jobs --loop            # long-running worker (e.g. a Render background worker)
    python manage.py run_jobs                   # drain the queue once and exit (e.g. a cron job)

Jobs are claimed with one conditional UPDATE, so several workers can run side by side without ever executing the
same job twice. A job that was running when this process died is NOT re-run (bulk transfers/deletes are not all
idempotent): `reap_stalled_jobs` marks it failed and an admin decides.
"""
import logging
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from crm import deferred, jobs, services
from crm.ops import shared
from tenancy.commands import platform_command

logger = logging.getLogger("crm.jobs")


@platform_command
class Command(BaseCommand):
    help = "Run queued bulk jobs (worker mode)."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep polling for new jobs.")
        parser.add_argument("--sleep", type=float, default=5.0, help="Seconds between polls when idle (default 5).")
        parser.add_argument("--max-jobs", type=int, default=0, help="Stop after N jobs (0 = no limit).")

    def handle(self, *args, **opts):
        done, last_beat, last_tidy = 0, 0.0, 0.0
        while True:
            close_old_connections()
            now = time.time()
            try:
                if now - last_beat >= 15:                    # worker health signal read by the reliability manager
                    shared.write("worker:run_jobs", {"at": now})
                    last_beat = now
                if now - last_tidy >= 120:                   # recover interrupted exports, drop expired files
                    deferred.recover_stuck()
                    deferred.purge_expired()
                    last_tidy = now
                pk = jobs.claim_next_queued()
                if pk is not None:
                    services._run_job(pk, close=False)   # execute_job records failures on the job row itself
                    done += 1
                    self.stdout.write(f"job {pk} finished")
                    if opts["max_jobs"] and done >= opts["max_jobs"]:
                        break
                    continue
            except Exception:  # noqa: BLE001 - a transient DB error must not kill a long-running worker
                logger.exception("run_jobs: error while claiming/running a job")
                if not opts["loop"]:
                    raise
            if not opts["loop"]:
                break
            time.sleep(max(0.5, opts["sleep"]))
        self.stdout.write(f"{done} job(s) processed.")
