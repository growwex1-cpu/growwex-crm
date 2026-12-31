"""
Deliver / retry the Lead -> n8n -> Google Sheets sync queue.

    python manage.py process_lead_sync                 # send everything that is due, then exit
    python manage.py process_lead_sync --loop          # keep running (worker process), every 15 s
    python manage.py process_lead_sync --status        # queue counts + recent failures, sends nothing
    python manage.py process_lead_sync --requeue-failed   # give up-for-good events one more round
    python manage.py process_lead_sync --enqueue KM-1050,KM-1051   # force a fresh send of these leads
    python manage.py process_lead_sync --prune-days 30 # delete finished events older than 30 days

Normal saves already deliver in the background; this command is the guaranteed retry driver
(run it as a Render Background Worker with --loop; see docs/QUEUE_AND_BUSY_FIX.md) and the manual repair tool.
"""
import time
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count
from django.utils import timezone

from crm import lead_sync
from crm.models import Lead, LeadSyncEvent
from tenancy.commands import per_organization


@per_organization
class Command(BaseCommand):
    help = "Deliver and retry queued Lead -> n8n -> Google Sheets sync events."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep running instead of exiting.")
        parser.add_argument("--interval", type=int, default=15, help="Seconds between passes with --loop.")
        parser.add_argument("--limit", type=int, default=200, help="Max events per pass.")
        parser.add_argument("--status", action="store_true", help="Show queue status and exit.")
        parser.add_argument("--requeue-failed", action="store_true", help="Reset 'failed' events to pending.")
        parser.add_argument("--enqueue", default="", help="Comma-separated Lead IDs (KM-1050) to force-resync.")
        parser.add_argument("--prune-days", type=int, default=0, help="Delete finished (success/skipped) events older than N days. Failed events are kept for review.")

    def handle(self, *args, **o):
        if o["status"]:
            return self._status()
        if o["prune_days"]:
            cutoff = timezone.now() - timedelta(days=o["prune_days"])
            n = LeadSyncEvent.objects.filter(
                status__in=[LeadSyncEvent.SUCCESS, LeadSyncEvent.SKIPPED], created_at__lt=cutoff).delete()[0]   # failed events are never auto-deleted
            self.stdout.write(f"Pruned {n} old sync events.")
        if o["requeue_failed"]:
            n = 0
            for ev in LeadSyncEvent.objects.filter(status=LeadSyncEvent.FAILED):
                if LeadSyncEvent.objects.filter(lead_id=ev.lead_id, status=LeadSyncEvent.PENDING).exists():
                    continue  # a newer pending event already covers this lead
                ev.status, ev.attempts, ev.next_attempt_at = LeadSyncEvent.PENDING, 0, timezone.now()
                ev.save(update_fields=["status", "attempts", "next_attempt_at"])
                n += 1
            self.stdout.write(f"Re-queued {n} failed events.")
        if o["enqueue"]:
            for code in [c.strip() for c in o["enqueue"].split(",") if c.strip()]:
                prefix = Lead.LEAD_ID_PREFIX + "-"
                if not code.upper().startswith(prefix) or not code[len(prefix):].isdigit():
                    raise CommandError(f"'{code}' is not a Lead ID like {prefix}1050.")
                pk = int(code[len(prefix):])
                if not Lead.objects.filter(pk=pk).exists():
                    raise CommandError(f"Lead {code} does not exist.")
                lead_sync.enqueue_lead_sync(pk, "manual_resync", force=True)
                self.stdout.write(f"Queued {code}.")

        if not o["loop"]:
            handled = lead_sync.drain_due_events(limit=o["limit"])
            self.stdout.write(f"Processed {handled} sync events.")
            return
        self._run_forever(o)

    def _run_forever(self, o):
        """The worker process. A crash inside one pass is logged and the loop carries on; SIGTERM (a Render deploy or
        restart) finishes the event in flight, then exits cleanly. Every pass writes the heartbeat the Operations
        dashboard reads."""
        import logging
        import signal

        log = logging.getLogger("crm.lead_sync.worker")
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: lead_sync.request_stop())
        self.stdout.write(f"Lead sync worker started (interval {o['interval']} s).")
        log.info("lead sync worker started interval=%ss limit=%s", o["interval"], o["limit"])
        passes = 0
        while not lead_sync._stop.is_set():
            lead_sync.heartbeat("worker", force=True)
            try:
                handled = lead_sync.drain_due_events(limit=o["limit"])
                passes += 1
                if handled or passes % 20 == 0:
                    log.info("lead sync pass handled=%s", handled)
            except Exception:  # noqa: BLE001 - one bad pass must not kill the worker
                log.exception("lead sync pass crashed; continuing")
                from django.db import close_old_connections

                close_old_connections()   # a dropped DB connection is re-opened on the next pass
            lead_sync._stop.wait(o["interval"])
        log.info("lead sync worker stopped")
        self.stdout.write("Lead sync worker stopped.")

    def _status(self):
        counts = dict(LeadSyncEvent.objects.values_list("status").annotate(c=Count("id")).values_list("status", "c"))
        for key, label in LeadSyncEvent.STATUS_CHOICES:
            self.stdout.write(f"{label:<11}{counts.get(key, 0)}")
        from crm.ops import shared

        beat = shared.read(lead_sync.HEARTBEAT_KEY, include_expired=True)
        self.stdout.write("Last drain pass: " + (f"{time.time() - float(beat['at']):.0f} s ago ({beat.get('source', '?')})" if beat and beat.get("at") else "never recorded"))
        due = LeadSyncEvent.objects.filter(status=LeadSyncEvent.PENDING, next_attempt_at__lte=timezone.now()).count()
        self.stdout.write(f"Due now: {due}")
        recent = LeadSyncEvent.objects.exclude(last_error="").order_by("-id")[:10]
        for ev in recent:
            self.stdout.write(f"  {ev.lead_reference_id} [{ev.status}] attempts={ev.attempts} {ev.last_error[:120]}")
