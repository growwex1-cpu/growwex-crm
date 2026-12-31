"""Helper for retiring the shared legacy N8N_API_KEY in favour of per-organisation keys. It NEVER revokes or changes the legacy key.

    python manage.py n8n_key_migration status
    python manage.py n8n_key_migration issue --org growwex --purpose leads        # prints the new key ONCE; revokes nothing
    python manage.py n8n_key_migration check --key-env NEW_KEY_VAR               # which organisation does this key resolve to?
"""
import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.test import RequestFactory

from tenancy import apikeys
from tenancy.audit import platform_audit
from tenancy.models import Organization, OrganizationApiKey, PlatformSetting


class Command(BaseCommand):
    help = "Status / issue / check for the move from the legacy shared n8n key to organisation keys (never revokes the legacy key)."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["status", "issue", "check"])
        parser.add_argument("--org", help="Organisation slug (issue).")
        parser.add_argument("--purpose", default="leads")
        parser.add_argument("--key-env", help="Name of an environment variable holding the key to check (keeps it out of shell history).")

    def handle(self, *a, **o):
        act = o["action"]
        if act == "status":
            last = PlatformSetting.objects.filter(key="legacy_n8n_key_last_used").values_list("value", flat=True).first()
            self.stdout.write(f"Legacy N8N_API_KEY configured : {'yes' if getattr(settings, 'N8N_API_KEY', '') else 'no'}")
            self.stdout.write(f"Legacy key accepted           : {'yes' if apikeys.legacy_key_enabled() else 'NO (N8N_LEGACY_KEY_ENABLED=0)'}")
            self.stdout.write(f"Legacy key last used          : {last or 'never recorded'}")
            for org in Organization.objects.order_by("slug"):
                live = OrganizationApiKey.objects.filter(organization=org, revoked_at__isnull=True).count()
                self.stdout.write(f"  {org.slug:<20} live organisation keys: {live}")
        elif act == "issue":
            org = Organization.objects.filter(slug=o["org"] or "").first()
            if org is None:
                raise CommandError("Unknown organisation slug (use --org).")
            raw = apikeys.issue_key(org, o["purpose"])
            platform_audit(None, "org_api_key_issued", organization=org, detail=f"via n8n_key_migration (purpose={o['purpose']}); no key revoked")
            self.stdout.write("New key (shown once; store it in n8n credentials / a secret manager):")
            self.stdout.write(raw)
            self.stdout.write("Nothing was revoked. The legacy key keeps working until the owner retires it.")
        else:
            var = o.get("key_env")
            raw = os.environ.get(var or "", "")
            if not raw:
                raise CommandError("Give --key-env NAME of an environment variable that contains the key.")
            req = RequestFactory().get("/", HTTP_X_N8N_API_KEY=raw)
            org = apikeys.org_from_api_key(req)
            self.stdout.write(f"Key resolves to: {org.slug if org else 'NOTHING (invalid, revoked or organisation unusable)'}")
