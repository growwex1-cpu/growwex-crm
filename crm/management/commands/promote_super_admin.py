"""
Explicit, auditable Super Admin bootstrap.

    python manage.py promote_super_admin <username-or-email> --confirm

Nothing else in the CRM can create the FIRST Super Admin: migrations never promote anybody (they only map accounts that
already were Django superusers), the Roles / Staff screens only let an existing Super Admin grant it, and
`createsuperuser` / `create_initial_superuser` create Django superusers (which are Super Admins) from the server shell.
Use this command to make an existing account a Super Admin, e.g. after upgrading an install whose admins were never
Django superusers.
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from crm import rbac, services, super_admin_guard as guard
from crm.models import StaffProfile
from tenancy.commands import platform_command


@platform_command
class Command(BaseCommand):
    help = "Make an existing, active account a Super Admin (explicit --confirm required)."

    def add_arguments(self, parser):
        parser.add_argument("identifier", help="Username or email of the account")
        parser.add_argument("--confirm", action="store_true", help="Really do it")

    def handle(self, *args, identifier, confirm, **options):
        User = get_user_model()
        user = (User.objects.filter(username__iexact=identifier).first()
                or User.objects.filter(email__iexact=identifier).first())
        if user is None:
            raise CommandError(f"No account matches '{identifier}'.")
        profile = getattr(user, "staff_profile", None)
        if profile is None or profile.status != StaffProfile.STATUS_ACTIVE or not user.is_active:
            raise CommandError("That account is inactive. Activate it first.")
        if user.is_superuser:
            self.stdout.write(self.style.SUCCESS(f"{user.username} is already a Super Admin. Nothing to do."))
            return
        if guard.exclusive_enabled() and guard.has_active_super_admin():
            raise CommandError("A Super Admin already exists and the exclusive Super Admin policy allows exactly one. This command only works "
                               "when no Super Admin is active (recovery after a lock-out).")
        if not confirm:
            raise CommandError(f"This gives {user.username} control of every account and role. Re-run with --confirm.")
        from tenancy.access import active_membership
        from tenancy.context import organization_context

        membership = active_membership(user)
        if membership is None:
            raise CommandError("That account belongs to no organisation.")
        with organization_context(membership.organization):      # roles are per organisation
            self._promote(user)

    def _promote(self, user):
        rbac.ensure_default_roles()
        with transaction.atomic(), guard.allow_super_admin_change():
            rbac.apply_role(user, rbac.role_for_choice("super_admin"))
            services.log_audit(None, "role_assigned", f"{user.username} made Super Admin from the command line",
                               {"via": "promote_super_admin"}, "user", user.pk)
        self.stdout.write(self.style.SUCCESS(f"{user.username} is now a Super Admin."))
