"""Re-encrypt authenticator secrets with the FIRST key in MFA_ENCRYPTION_KEYS. Nobody has to re-enrol.

    python manage.py rotate_mfa_keys            # dry run
    python manage.py rotate_mfa_keys --apply
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from tenancy import mfa
from tenancy.models import PlatformOwnerMFA


class Command(BaseCommand):
    help = "Re-encrypt MFA secrets with the newest key."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, apply=False, **kw):
        with transaction.atomic():
            rows = list(PlatformOwnerMFA.objects.select_for_update())
            plain = [(row, mfa.decrypt_secret(row.secret_enc)) for row in rows]
            bad = [row.user_id for row, secret in plain if secret is None]
            if bad:
                raise CommandError(f"Cannot decrypt user id(s) {bad}. Add the old key back to MFA_ENCRYPTION_KEYS. Nothing changed.")
            if apply:
                for row, secret in plain:
                    row.secret_enc = mfa.encrypt_secret(secret)
                    row.save(update_fields=["secret_enc"])
        self.stdout.write(f"{len(rows)} secret(s) {'re-encrypted' if apply else 'readable (dry run)'}.")
