from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from tenancy.context import organization_context
from tenancy.models import Organization, OrganizationMembership, PlatformOwner


class Command(BaseCommand):
    help = "Recovery/bootstrap: make an existing user a Platform Owner (server shell only). Refuses when an active owner exists unless --force."

    def add_arguments(self, p):
        p.add_argument("username")
        p.add_argument("--force", action="store_true", help="add an additional owner although one is active")

    def handle(self, *a, **o):
        user = get_user_model()._default_manager.filter(username=o["username"], is_active=True).first()
        if user is None:
            raise CommandError("No active user with that username.")
        if PlatformOwner.objects.filter(user=user, is_active=True).exists():
            self._join_home_org(user)
            self.stdout.write(self.style.SUCCESS(f"{user.username} is already a Platform Owner. Nothing changed."))
            return
        if PlatformOwner.objects.filter(is_active=True).exists() and not o["force"]:
            raise CommandError("An active Platform Owner already exists. Use --force to add another.")
        owner, created = PlatformOwner.objects.get_or_create(user=user)
        if not owner.is_active:
            owner.is_active = True
            owner.save()
        self._join_home_org(user)
        self.stdout.write(self.style.SUCCESS(f"{user.username} is a Platform Owner."))

    def _join_home_org(self, user):
        """On a fresh install the superuser is created after the backfill, so it belongs to no organisation and every
        CRM page would be unavailable. Join the Growwex organisation; an existing membership is left alone."""
        org = Organization.objects.filter(slug="growwex").first()
        if org and not OrganizationMembership.objects.filter(user=user).exists():
            with organization_context(org):
                OrganizationMembership.objects.create(user=user, organization=org, org_role="admin", is_active=True)
            self.stdout.write(f"{user.username} joined the {org.name} organisation.")
