"""Plan / perform the copy of EXISTING local customer files into the configured S3-compatible bucket.

DRY RUN BY DEFAULT: it only lists what would be copied. Nothing is uploaded, changed or deleted unless the owner has approved the
move and passes BOTH --execute and --owner-approved. Local files are never deleted by this command.

    python manage.py storage_migrate                                   # dry run: counts + sample
    python manage.py storage_migrate --execute --owner-approved        # copy files to the bucket (keeps the local copies)
    python manage.py storage_migrate --execute --owner-approved --update-rows     # also point import rows at the bucket

Logos keep the same relative name, so their database rows need no change. Import files are copied to org-<id>/imports/.
"""
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError

from tenancy import storage
from tenancy.context import platform_scope
from tenancy.models import Organization


class Command(BaseCommand):
    help = "Dry-run (default) or approved copy of existing local files to S3-compatible storage. Never deletes anything."

    def add_arguments(self, parser):
        parser.add_argument("--execute", action="store_true")
        parser.add_argument("--owner-approved", action="store_true", help="Required with --execute: the owner approved copying customer files.")
        parser.add_argument("--update-rows", action="store_true", help="Point ImportBatch.stored_path at the bucket copy (after copying).")

    def handle(self, *a, **o):
        if o["execute"] and not o["owner_approved"]:
            raise CommandError("--execute also needs --owner-approved (customer files are never uploaded without the owner's approval).")
        if o["execute"] and not storage.is_s3():
            raise CommandError("Set FILE_STORAGE_BACKEND=s3 and the S3_* variables first; there is nowhere to copy to.")
        from crm.models import ImportBatch
        plan = []
        with platform_scope():
            for org in Organization.objects.exclude(logo=""):
                src = Path(settings.MEDIA_ROOT) / org.logo.name
                plan.append(("logo", org.pk, org.logo.name, src, None))
            for b in ImportBatch.all_orgs.exclude(stored_path="").exclude(stored_path__startswith=storage.S3_MARK).exclude(organization__isnull=True):
                plan.append(("import", b.organization_id, Path(b.stored_path).name, Path(b.stored_path), b))
        missing = [p for p in plan if not p[3].exists()]
        self.stdout.write(f"{len(plan)} file(s) found ({sum(1 for p in plan if p[0] == 'logo')} logos, {sum(1 for p in plan if p[0] == 'import')} imports); "
                          f"{len(missing)} listed but missing on disk.")
        if not o["execute"]:
            self.stdout.write("DRY RUN: nothing copied. Re-run with --execute --owner-approved after the owner approves.")
            return
        s3, done = storage.build_s3_storage(), 0
        for kind, org_id, name, path, batch in plan:
            if not path.exists():
                continue
            with open(path, "rb") as fh:
                if kind == "logo":
                    s3.save(name, ContentFile(fh.read()))
                else:
                    key = s3.save(storage.tenant_key(org_id, "imports", name), ContentFile(fh.read()))
                    if o["update_rows"]:
                        type(batch).all_orgs.filter(pk=batch.pk).update(stored_path=storage.S3_MARK + key)
            done += 1
        self.stdout.write(self.style.SUCCESS(f"Copied {done} file(s). Local copies were left in place."))
