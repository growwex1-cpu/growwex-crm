"""Check the environment before (or after) a deploy. Reads only; prints variable NAMES and states, never values.

    python manage.py preflight            # exit code 1 if anything blocks a launch
"""
from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from tenancy.services import email_is_configured


def checks():
    import os
    env = os.environ.get
    out = []

    def add(level, name, ok, hint):
        out.append(("OK" if ok else level, name, "" if ok else hint))

    add("BLOCK", "DEBUG off", not settings.DEBUG, "unset DEBUG")
    add("BLOCK", "secret key", len(settings.SECRET_KEY) >= 40, "set a long DJANGO_SECRET_KEY")
    add("BLOCK", "PostgreSQL", connection.vendor == "postgresql", "set DATABASE_URL; SQLite on Render loses data")
    try:
        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
        add("BLOCK", "migrations applied", not pending, f"{len(pending)} pending")
    except Exception as exc:
        add("BLOCK", "database reachable", False, type(exc).__name__)
    add("BLOCK", "file storage survives a deploy", settings.FILE_STORAGE_BACKEND == "s3" or bool(env("MEDIA_ROOT")),
        "set FILE_STORAGE_BACKEND=s3, or MEDIA_ROOT on a persistent disk")
    add("BLOCK", "e-mail (invites, demo approval, invoices)", email_is_configured(), "set EMAIL_HOST and credentials")
    add("BLOCK", "password-reset e-mail webhook", bool(settings.N8N_AUTH_EMAIL_WEBHOOK_URL) and bool(settings.PUBLIC_BASE_URL),
        "set N8N_AUTH_EMAIL_WEBHOOK_URL and PUBLIC_BASE_URL (or configure it in Settings -> Integrations)")
    add("WARN", "lead sync webhook", bool(settings.N8N_LEAD_WEBHOOK_URL), "set N8N_LEAD_WEBHOOK_URL or use Settings -> Integrations")
    add("WARN", "lead webhook authentication", bool(settings.N8N_LEAD_WEBHOOK_KEY), "set N8N_LEAD_WEBHOOK_KEY and require it in n8n")
    add("WARN", "passkeys", bool(settings.WEBAUTHN_RP_ID and settings.WEBAUTHN_ALLOWED_ORIGINS), "set WEBAUTHN_RP_ID and WEBAUTHN_ALLOWED_ORIGINS")
    add("WARN", "MFA encryption keys", bool(settings.MFA_ENCRYPTION_KEYS), "set MFA_ENCRYPTION_KEYS (see docs/security)")
    add("WARN", "proxy-aware rate limit", settings.AUTH_THROTTLE_TRUSTED_PROXIES >= 1, "set AUTH_THROTTLE_TRUSTED_PROXIES=1 on Render")
    add("WARN", "HSTS", settings.SECURE_HSTS_SECONDS > 0, "set SECURE_HSTS_SECONDS=3600 once HTTPS works")
    add("WARN", "CSP enforced", settings.CSP_MODE == "enforce", "set CSP_MODE=enforce after checking report-only")
    return out


class Command(BaseCommand):
    help = "Production readiness of this environment."

    def handle(self, *args, **options):
        rows = checks()
        for level, name, hint in rows:
            self.stdout.write(f"{level:5}  {name}{'  -> ' + hint if hint else ''}")
        blocked = sum(r[0] == "BLOCK" for r in rows)
        self.stdout.write(f"{blocked} blocker(s), {sum(r[0] == 'WARN' for r in rows)} warning(s)")
        if blocked:
            raise SystemExit(1)
