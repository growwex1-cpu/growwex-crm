"""
Process queued call recordings into transcripts and AI summaries (background worker / cron).

    python manage.py process_call_ai                 # handle everything that is due, then exit
    python manage.py process_call_ai --loop          # keep running (Render Background Worker), every 20 s
    python manage.py process_call_ai --status        # queue counts, processes nothing
    python manage.py process_call_ai --requeue       # give failed / skipped calls (that have audio or a transcript) another round

Needs CALL_AI_PROVIDER + CALL_AI_API_KEY (+ CALL_STT_API_KEY for audio) in the SERVER environment and the organisation setting
"AI call summaries" switched on. See docs/AI_PROVIDER_CONFIGURATION.md.
"""
import time

from django.core.management.base import BaseCommand
from django.db.models import Count

from crm.models import CallInsight
from crm.smartcalls import pipeline
from tenancy.commands import per_organization


@per_organization
class Command(BaseCommand):
    help = "Transcribe stored call recordings and generate AI call summaries."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true")
        parser.add_argument("--interval", type=int, default=20)
        parser.add_argument("--limit", type=int, default=20, help="Max calls per pass.")
        parser.add_argument("--status", action="store_true")
        parser.add_argument("--requeue", action="store_true")

    def handle(self, *args, **o):
        if o["status"]:
            rows = CallInsight.objects.values("ai_status").annotate(n=Count("id")).order_by("ai_status")
            for r in rows:
                self.stdout.write(f"{r['ai_status']}: {r['n']}")
            return
        if o["requeue"]:
            self.stdout.write(f"Re-queued {pipeline.requeue()} call(s).")
        while True:
            counts = pipeline.run_once(limit=o["limit"])
            if counts:
                self.stdout.write(", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
            if not o["loop"]:
                return
            time.sleep(max(5, o["interval"]))
