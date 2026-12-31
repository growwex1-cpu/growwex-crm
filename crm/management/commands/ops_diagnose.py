"""
Run the diagnostics engine from the command line (e.g. as a cron job).

    python manage.py ops_diagnose                 # one run, prints the findings
    python manage.py ops_diagnose --loop --interval 300
    python manage.py ops_diagnose --no-ai

A separate process has no request metrics of the web workers, so this command reports resources, database health and
backlogs (jobs, imports, lead sync). The per-request analysis lives in the web process (Diagnostics page).
"""
import time

from django.core.management.base import BaseCommand

from crm.ops import ai, service
from tenancy.commands import platform_command


@platform_command
class Command(BaseCommand):
    help = "Collect a health snapshot, apply the diagnostic rules and record events (never changes data)."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true")
        parser.add_argument("--interval", type=int, default=300)
        parser.add_argument("--no-ai", action="store_true", help="Skip the optional AI advice even if configured.")

    def handle(self, *args, **opts):
        while True:
            result = service.run_diagnostics(use_ai=False if opts["no_ai"] else ai.configured())
            findings = [f for f in result["findings"] if f.severity != "info"]
            self.stdout.write(f"{len(findings)} finding(s); {len(result['recorded'])} newly recorded.")
            for f in findings:
                self.stdout.write(f"  [{f.severity}] {f.title}")
            if result["ai"].get("text"):
                self.stdout.write("AI advice (advisory only):\n" + result["ai"]["text"])
            if not opts["loop"]:
                return
            time.sleep(max(30, opts["interval"]))
