"""Give existing organisations that have NO requirement list the standard one. Changes nothing else.

    python manage.py seed_org_catalog            # dry run
    python manage.py seed_org_catalog --apply
"""
from django.core.management.base import BaseCommand

from tenancy.context import organization_context
from tenancy.models import Organization
from tenancy.org_seed import seed_organisation


class Command(BaseCommand):
    help = "Seed the default requirement and document lists where an organisation has none."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, apply=False, **options):
        from crm.models import DocumentType, RequirementCategory
        for org in Organization.objects.order_by("pk"):
            with organization_context(org):
                empty = not RequirementCategory.objects.exists() or not DocumentType.objects.exists()
            if not empty:
                continue
            if apply:
                reqs, docs = seed_organisation(org)
                self.stdout.write(f"{org.name}: added {reqs} requirements, {docs} document types")
            else:
                self.stdout.write(f"{org.name}: would be seeded")
