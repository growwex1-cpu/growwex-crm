"""
Establish ownership of existing staff e-mail addresses (nothing is verified automatically by the upgrade).

  manage.py verify_staff_emails                       list every active account and whether its e-mail is verified
  manage.py verify_staff_emails --send                e-mail each UNVERIFIED account a verification link (via n8n);
                                                      the owner proves control by clicking it
  manage.py verify_staff_emails --attest user1 user2  an operator vouches for these accounts (audit-logged, no e-mail)

--send needs PUBLIC_BASE_URL and N8N_AUTH_EMAIL_WEBHOOK_URL. It skips accounts that were sent a link in the last 24 hours.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from crm import auth_tokens, services
from crm.models import AuthToken, StaffProfile
from crm.security_tokens import mask_email
from tenancy.commands import platform_command

User = get_user_model()


@platform_command
class Command(BaseCommand):
    help = "List / verify staff e-mail ownership (password-reset e-mails go only to verified addresses)."

    def add_arguments(self, parser):
        parser.add_argument("--send", action="store_true", help="Send verification e-mails to unverified accounts.")
        parser.add_argument("--attest", nargs="+", metavar="USERNAME", help="Mark these accounts' e-mails verified (operator attestation).")

    def handle(self, *args, **opts):
        profiles = StaffProfile.objects.filter(status=StaffProfile.STATUS_ACTIVE, user__is_active=True).select_related("user").order_by("user__username")
        if opts["attest"]:
            return self._attest(opts["attest"])
        if opts["send"]:
            return self._send(profiles)
        unverified = 0
        for p in profiles:
            state = "verified" if p.email_verified else ("NO E-MAIL" if not p.user.email else "unverified")
            unverified += 0 if p.email_verified else 1
            self.stdout.write(f"{p.user.username:<24} {mask_email(p.user.email):<32} {state}")
        self.stdout.write(f"\n{unverified} of {profiles.count()} active accounts are not verified.")

    def _attest(self, usernames):
        for name in usernames:
            user = User.objects.filter(username=name).first()
            if user is None or not user.email:
                self.stderr.write(f"skip {name}: no such account or no e-mail address")
                continue
            profile, _ = StaffProfile.objects.get_or_create(user=user)
            profile.email_verified, profile.email_verified_at = True, timezone.now()
            profile.save(update_fields=["email_verified", "email_verified_at"])
            services.log_audit(None, "staff_email_verified", f"E-mail attested by operator for {name}",
                               {"email": mask_email(user.email), "via": "management_command"}, "user", user.pk)
            self.stdout.write(f"verified {name}")

    def _send(self, profiles):
        from crm import webhooks

        problem = webhooks.resolve(webhooks.STAFF_WELCOME).problem()
        if not settings.PUBLIC_BASE_URL:
            raise CommandError("Set PUBLIC_BASE_URL first.")
        if problem:
            raise CommandError(problem)
        recent = timezone.now() - timedelta(hours=24)
        sent = failed = skipped = 0
        for p in profiles.filter(email_verified=False).exclude(user__email=""):
            if AuthToken.objects.filter(user=p.user, purpose=AuthToken.PURPOSE_VERIFY_EMAIL, created_at__gte=recent,
                                        delivery_status=AuthToken.DELIVERY_SENT).exists():
                skipped += 1
                continue
            ok, _msg = auth_tokens.send_verification(p.user, None, None)
            sent, failed = sent + ok, failed + (not ok)
        self.stdout.write(f"sent {sent}, failed {failed}, skipped (already sent in 24h) {skipped}")
