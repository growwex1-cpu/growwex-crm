from django.core.management.base import BaseCommand, CommandError

from tenancy.commands import platform_command
from tenancy.models import Organization


@platform_command
class Command(BaseCommand):
    help = ("Assign tenant rows whose organization is NULL (e.g. created by the OLD code after a code-only rollback) to one organisation. "
            "Dry-run unless --apply. Only touches rows where organization IS NULL; never rewrites a row that already has an organisation.")

    def add_arguments(self, p):
        p.add_argument("--org", default="growwex", help="organisation slug that receives the rows (default: growwex)")
        p.add_argument("--apply", action="store_true")

    def handle(self, *a, **o):
        from django.apps import apps
        org = Organization.objects.filter(slug=o["org"]).first()
        if org is None:
            raise CommandError(f"No organisation '{o['org']}'.")
        total = 0
        for app in ("crm", "engage"):
            for model in apps.get_app_config(app).get_models():
                if not any(f.name == "organization" for f in model._meta.fields):
                    continue
                qs = model.all_orgs.filter(organization__isnull=True)
                n = qs.count()
                if n:
                    total += n
                    self.stdout.write(f"{model._meta.label}: {n} row(s) without an organisation")
                    if o["apply"]:
                        qs.update(organization=org)
        self.stdout.write(self.style.SUCCESS(f"{total} row(s) {'assigned to ' + org.slug if o['apply'] else 'found (dry run, nothing changed; use --apply)'}"))
