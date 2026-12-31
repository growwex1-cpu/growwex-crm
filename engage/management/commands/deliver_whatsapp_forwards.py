"""Drain the WhatsApp webhook forwarding outbox (retries to n8n) and re-process failed local events.
Run from a scheduler (Render cron every minute) or as a worker:  python manage.py deliver_whatsapp_forwards --loop"""
import time

from django.core.management.base import BaseCommand

from engage.whatsapp import gateway
from tenancy.commands import per_organization


@per_organization
class Command(BaseCommand):
    help = "Deliver due WhatsApp webhook forwards to n8n, retry failed local processing, prune old raw events."

    def add_arguments(self, parser):
        parser.add_argument("--loop", action="store_true", help="Keep running instead of one pass.")
        parser.add_argument("--interval", type=int, default=30, help="Seconds between passes with --loop.")

    def handle(self, *args, **opts):
        while True:
            self.stdout.write(str(gateway.dispatch_due()))
            if not opts["loop"]:
                return
            time.sleep(max(5, opts["interval"]))
