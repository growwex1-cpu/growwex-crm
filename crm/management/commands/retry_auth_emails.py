"""Re-issue and re-send password-reset / verification e-mails whose hand-over to n8n failed (cron: every 10 minutes)."""
from django.core.management.base import BaseCommand

from crm import auth_tokens
from tenancy.commands import platform_command


@platform_command
class Command(BaseCommand):
    help = "Retry failed password-reset / e-mail-verification deliveries (new links; the old raw tokens are not stored)."

    def add_arguments(self, parser):
        parser.add_argument("--max-age-minutes", type=int, default=60)

    def handle(self, *args, **opts):
        sent = auth_tokens.retry_failed(max_age_minutes=opts["max_age_minutes"])
        self.stdout.write(f"re-sent: {sent}")
