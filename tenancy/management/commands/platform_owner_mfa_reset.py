"""Administrative MFA recovery for a Platform Owner who has lost BOTH their authenticator and their recovery codes.

This is deliberately NOT available from the web: it needs shell access to the deployment (the infrastructure credential is the
second factor of the recovery process) plus a written record of how the owner's identity was verified out-of-band.

    python manage.py platform_owner_mfa_reset <username> --verified-by "Name of verifier" --ticket "SEC-123" --reason "lost phone" --yes

Effect: factor + recovery codes deleted, every session of that owner destroyed, the owner must enrol a NEW authenticator at the next
sign-in (when PLATFORM_OWNER_MFA_REQUIRED=1). An audit event is written. Nothing else about the account changes.
"""
import getpass

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from tenancy import mfa, security, throttle
from tenancy.access import is_platform_owner
from tenancy.audit import platform_audit


class Command(BaseCommand):
    help = "Reset a Platform Owner's MFA after out-of-band identity verification (shell access required)."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--verified-by", required=True, help="Who verified the owner's identity, and how (name; method).")
        parser.add_argument("--ticket", required=True, help="Reference of the recovery request (ticket / e-mail thread).")
        parser.add_argument("--reason", required=True)
        parser.add_argument("--yes", action="store_true", help="Confirm (required).")
        parser.add_argument("--allow-non-owner", action="store_true", help="Reset an organisation admin or staff account.")

    def handle(self, *args, **o):
        U = get_user_model()
        user = U.objects.filter(username__iexact=o["username"]).first()
        if not user or not (is_platform_owner(user) or o.get("allow_non_owner")):
            raise CommandError("No active Platform Owner with that username.")      # same answer for 'no user' and 'not an owner'
        if not o["yes"]:
            raise CommandError("Add --yes to confirm. This removes the owner's authenticator and recovery codes and ends all their sessions.")
        from django.utils import timezone
        from tenancy.factors import has_factor, passkeys_of
        had = has_factor(user)
        mfa.disable(user)
        passkeys_of(user).update(revoked_at=timezone.now())
        ended = security.destroy_user_sessions(user.pk)
        for scope in ("mfa:user",):
            throttle._clear(scope, user.pk)
        operator = getpass.getuser()
        platform_audit(user, "mfa_reset_admin", detail=(
            f"operator={operator}; verified_by={o['verified_by']}; ticket={o['ticket']}; reason={o['reason']}; "
            f"had_factor={had}; sessions_ended={ended}"))
        self.stdout.write(self.style.SUCCESS(f"MFA reset for {user.get_username()}: {ended} session(s) ended. They must enrol a new authenticator at next sign-in."))
