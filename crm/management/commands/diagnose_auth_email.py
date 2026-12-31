"""
Read-only diagnosis of staff e-mail verification and password-reset delivery (n8n "Auth E-mail" workflow).

    python manage.py diagnose_auth_email            # configuration + recent results
    python manage.py diagnose_auth_email --probe    # also sends n8n's harmless test event to each webhook (no e-mail is sent)

Prints variable NAMES and yes/no answers, the webhook HOST (never the path/token), counts and short reasons. It never prints a
key, secret, URL path, token, password or e-mail address. Exit code 1 when something is missing.
"""
from urllib.parse import urlparse

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Count

from crm import auth_tokens, webhooks
from crm.models import AuthToken, StaffProfile
from tenancy.commands import platform_command


@platform_command
class Command(BaseCommand):
    help = "Explain why verification / password-reset e-mails are (not) reaching n8n. Read-only."

    def add_arguments(self, parser):
        parser.add_argument("--probe", action="store_true", help="Send n8n's test event to each webhook (never sends an e-mail).")

    def handle(self, *args, **opts):
        out, bad = self.stdout.write, 0
        yes = lambda ok: "yes" if ok else "NO"
        out("== Environment (names only) ==")
        for name in ("N8N_WEBHOOK_KEY", "N8N_WEBHOOK_SECRET", "N8N_AUTH_EMAIL_WEBHOOK_URL", "PUBLIC_BASE_URL"):
            ok = bool(getattr(settings, name, ""))
            out(f"  {name:28} set: {yes(ok)}")
            bad += 0 if ok or name == "N8N_AUTH_EMAIL_WEBHOOK_URL" else 1
        out(f"  PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL = {settings.PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL}   (reset requests for unverified e-mails are ignored silently when True)")
        out(f"  AUTH_EMAIL_ASYNC = {settings.AUTH_EMAIL_ASYNC}   AUTH_EMAIL_TIMEOUT = {settings.AUTH_EMAIL_TIMEOUT}s   token minutes: reset {settings.PASSWORD_RESET_TOKEN_MINUTES}, verify {settings.EMAIL_VERIFY_TOKEN_HOURS}h")
        out("")
        out("== Webhooks used by auth e-mails (Settings -> Integrations -> n8n Automation) ==")
        for event, key in sorted(webhooks.AUTH_EVENT_WORKFLOW.items()):
            r = webhooks.resolve(key)
            host = urlparse(r.url).hostname if r.url else "-"
            problem = r.problem()
            bad += 1 if problem else 0
            out(f"  {event:17} -> card '{key}': enabled={yes(r.enabled)} configured={yes(r.configured)} source={r.source} host={host}" + (f"   PROBLEM: {problem}" if problem else ""))
        out("")
        out("== Staff e-mail verification ==")
        total = StaffProfile.objects.count()
        verified = StaffProfile.objects.filter(email_verified=True).count()
        out(f"  staff profiles: {total}   e-mail verified: {verified}   not verified: {total - verified}")
        out("")
        out("== Recent delivery results (last 20 tokens) ==")
        for row in AuthToken.objects.values("purpose", "delivery_status").annotate(n=Count("id")).order_by("purpose", "delivery_status"):
            out(f"  {row['purpose']:15} {row['delivery_status']:8} {row['n']}")
        for t in AuthToken.objects.exclude(last_error="").order_by("-id")[:5]:
            out(f"  token #{t.pk} {t.purpose}: {t.last_error[:160]}")
        if opts["probe"]:
            out("")
            out("== Probe (n8n test event; sends no e-mail) ==")
            for key in (webhooks.PASSWORD_RESET, webhooks.STAFF_WELCOME):
                res = webhooks.test_connection(key)
                bad += 0 if res.ok else 1
                out(f"  {key}: {'OK' if res.ok else 'FAILED'} - {res.message}")
        problems = auth_tokens.delivery_setup_summary()["problems"]
        out("")
        out("== Summary ==")
        for p in problems:
            out(f"  - {p}")
        out("  Nothing obviously missing in the CRM's own configuration." if not problems else "")
        if bad or problems:
            raise SystemExit(1)
