"""Persistent storage abstraction: tenant isolation, local default unchanged, S3-compatible round trip (moto)."""
import io
import tempfile
from pathlib import Path
from unittest import mock

import boto3
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from moto import mock_aws
from PIL import Image

from crm.models import ImportBatch
from tenancy import storage
from tenancy.context import organization_context
from tenancy.models import Organization
from .tests_isolation import make_admin, make_org

S3 = dict(FILE_STORAGE_BACKEND="s3", S3_BUCKET="gwx-test", S3_REGION="us-east-1", S3_ACCESS_KEY_ID="x", S3_SECRET_ACCESS_KEY="y",
          S3_ENDPOINT_URL="", S3_PREFIX="")


def png():
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "red").save(buf, "PNG")
    return buf.getvalue()


class KeyRuleTests(SimpleTestCase):
    def test_keys_are_tenant_prefixed_and_names_sanitised(self):
        k = storage.tenant_key(7, "imports", "../../etc/passwd leads (1).csv")
        self.assertTrue(k.startswith("org-7/imports/"))
        self.assertNotIn("..", k)
        self.assertTrue(k.endswith(".csv"))
        self.assertEqual(storage.safe_name("C:\\evil\\x.XLSX"), "x.XLSX")

    def test_foreign_traversal_absolute_and_malformed_keys_are_refused(self):
        good = "org-7/imports/abc-x.csv"
        self.assertEqual(storage.check_key(7, good), good)
        for bad in ("org-8/imports/abc-x.csv", "org-77/imports/x.csv", "/org-7/imports/x.csv", "org-7/../org-8/imports/x.csv", "org-7//x",
                    "org-7/./x", "org-7\\imports\\x", "org-7/imports/x\x00.csv", "", None, "ORG-7/imports/x.csv", "org-7"):
            with self.assertRaises(PermissionDenied, msg=repr(bad)):
                storage.check_key(7, bad)
        with self.assertRaises(PermissionDenied):
            storage.check_key(None, good)
        with self.assertRaises(PermissionDenied):
            storage.check_key("7; drop", good)

    def test_unknown_category_is_rejected(self):
        with self.assertRaises(ValueError):
            storage.tenant_key(1, "secrets", "x")


@override_settings(TENANCY_MODE="enforce", ATTENDANCE_ENFORCED=False)
class LocalDefaultTests(TestCase):
    tenancy_no_default_org = True

    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.uploads = tempfile.mkdtemp()
        self.org_a, self.org_b = make_org("Alpha", "alpha", "AL"), make_org("Beta", "beta", "BE")
        self.a, self.b = make_admin(self.org_a, "alice"), make_admin(self.org_b, "bob")

    def test_default_backend_is_local_and_import_files_stay_on_disk_in_org_folders(self):
        self.assertFalse(storage.is_s3())
        with override_settings(IMPORT_UPLOAD_DIR=self.uploads, MEDIA_ROOT=self.media):
            c = Client()
            c.force_login(self.a)
            r = c.post(reverse("import_new"), {"file": SimpleUploadedFile("leads.csv", b"Name,Phone\nA,9876543210\n"), "source_label": "t"})
            self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:200])
            with organization_context(self.org_a):
                batch = ImportBatch.objects.get()
            self.assertFalse(batch.stored_path.startswith("s3:"))
            self.assertIn(f"org_{self.org_a.pk}", batch.stored_path)          # unchanged legacy behaviour
            self.assertTrue(Path(batch.stored_path).exists())

    def test_new_logo_gets_a_tenant_path_and_is_served_only_to_its_own_organisation(self):
        with override_settings(MEDIA_ROOT=self.media):
            org = Organization.objects.get(pk=self.org_a.pk)
            org.logo.save("my logo.png", SimpleUploadedFile("my logo.png", png()))
            self.assertTrue(org.logo.name.startswith("org-logos/alpha/"))
            own, other, anon = Client(), Client(), Client()
            own.force_login(self.a)
            other.force_login(self.b)
            self.assertEqual(own.get(reverse("platform:org_logo", args=[org.pk])).status_code, 200)
            self.assertEqual(other.get(reverse("platform:org_logo", args=[org.pk])).status_code, 404)
            self.assertEqual(anon.get(reverse("platform:org_logo", args=[org.pk])).status_code, 404)

    def test_legacy_logo_names_still_work_and_foreign_or_traversal_names_do_not(self):
        with override_settings(MEDIA_ROOT=self.media):
            org = Organization.objects.get(pk=self.org_a.pk)
            legacy = Path(self.media) / "org_logos" / "old.png"
            legacy.parent.mkdir(parents=True)
            legacy.write_bytes(png())
            foreign = Path(self.media) / "org-logos" / "beta" / "x.png"
            foreign.parent.mkdir(parents=True)
            foreign.write_bytes(png())
            c = Client()
            c.force_login(self.a)
            for name, status in (("org_logos/old.png", 200), ("org-logos/beta/x.png", 404), ("org-logos/alpha/../beta/x.png", 404)):
                Organization.objects.filter(pk=org.pk).update(logo=name)
                self.assertEqual(c.get(reverse("platform:org_logo", args=[org.pk])).status_code, status, name)


@override_settings(TENANCY_MODE="enforce", ATTENDANCE_ENFORCED=False, **S3)
class S3Tests(TestCase):
    tenancy_no_default_org = True

    def setUp(self):
        self.mock = mock_aws()
        self.mock.start()
        self.addCleanup(self.mock.stop)
        self.s3 = boto3.client("s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y")
        self.s3.create_bucket(Bucket="gwx-test")
        self.org_a, self.org_b = make_org("Alpha", "alpha", "AL"), make_org("Beta", "beta", "BE")
        self.a, self.b = make_admin(self.org_a, "alice"), make_admin(self.org_b, "bob")
        self.uploads = tempfile.mkdtemp()

    def test_round_trip_and_objects_are_private_and_tenant_prefixed(self):
        key = storage.put(self.org_a.pk, "imports", "leads.csv", io.BytesIO(b"hello"))
        self.assertTrue(key.startswith(f"org-{self.org_a.pk}/imports/"))
        self.assertTrue(storage.exists(self.org_a.pk, key))
        with storage.open_file(self.org_a.pk, key) as fh:
            self.assertEqual(fh.read(), b"hello")
        acl = self.s3.get_object_acl(Bucket="gwx-test", Key=key)
        self.assertFalse([g for g in acl["Grants"] if "AllUsers" in str(g.get("Grantee", {}).get("URI", ""))])      # never public
        storage.delete(self.org_a.pk, key)
        self.assertFalse(storage.exists(self.org_a.pk, key))

    def test_another_tenant_cannot_read_check_or_delete_a_key(self):
        key = storage.put(self.org_a.pk, "imports", "secret.csv", io.BytesIO(b"top secret"))
        for op in (storage.open_file, storage.exists, storage.delete, storage.local_copy):
            with self.assertRaises(PermissionDenied, msg=op.__name__):
                op(self.org_b.pk, key)
        self.assertTrue(storage.exists(self.org_a.pk, key))

    @override_settings(S3_PREFIX="prod/growwex")
    def test_optional_bucket_prefix_is_applied_transparently(self):
        key = storage.put(self.org_a.pk, "logos", "a.png", io.BytesIO(png()))
        self.assertTrue(self.s3.list_objects_v2(Bucket="gwx-test", Prefix="prod/growwex/org-")["KeyCount"] >= 1)
        self.assertTrue(storage.exists(self.org_a.pk, key))

    def test_missing_configuration_fails_loudly_not_silently_to_disk(self):
        with override_settings(S3_BUCKET=""):
            with self.assertRaisesMessage(RuntimeError, "S3_BUCKET"):
                storage.put(self.org_a.pk, "imports", "x.csv", io.BytesIO(b"x"))

    def test_import_upload_goes_to_the_bucket_and_is_read_back_for_the_mapping_page(self):
        with override_settings(IMPORT_UPLOAD_DIR=self.uploads):
            c = Client()
            c.force_login(self.a)
            r = c.post(reverse("import_new"), {"file": SimpleUploadedFile("leads.csv", b"Name,Phone\nAsha,9876543210\n"), "source_label": "s3"})
            self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:200])
            with organization_context(self.org_a):
                batch = ImportBatch.objects.get()
            self.assertTrue(batch.stored_path.startswith(f"s3:org-{self.org_a.pk}/imports/"))
            self.assertEqual(list(Path(self.uploads).rglob("*.csv")), [])                      # no copy left on the ephemeral disk
            page = c.get(reverse("import_map", args=[batch.pk]))
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "Asha")                                                   # preview was read from object storage

    def test_a_forged_import_row_pointing_at_another_tenants_file_is_refused(self):
        key_b = storage.put(self.org_b.pk, "imports", "beta.csv", io.BytesIO(b"Name,Phone\nSecret,9000000000\n"))
        with organization_context(self.org_a):
            batch = ImportBatch.objects.create(code="IMP-X", file_name="x.csv", stored_path=storage.S3_MARK + key_b, file_type="csv",
                                               uploaded_by=self.a)
        from crm import importer
        with organization_context(self.org_a):
            with self.assertRaises(importer.ImportProblem):
                with importer.batch_file(batch):
                    pass
        self.assertEqual(self.s3.get_object(Bucket="gwx-test", Key=key_b)["Body"].read().startswith(b"Name"), True)   # untouched

    def test_logo_is_stored_privately_in_the_bucket_under_a_tenant_prefix_and_served_by_the_checked_view(self):
        # The field binds its storage when the process starts (FILE_STORAGE_BACKEND is a deployment setting), so the test re-binds it.
        patcher = mock.patch.object(Organization._meta.get_field("logo"), "storage", storage.logo_storage())
        patcher.start()
        self.addCleanup(patcher.stop)
        org = Organization.objects.get(pk=self.org_a.pk)
        org.logo.save("l.png", SimpleUploadedFile("l.png", png()))
        self.assertTrue(org.logo.name.startswith("org-logos/alpha/"))
        self.assertEqual(self.s3.list_objects_v2(Bucket="gwx-test", Prefix="org-logos/alpha/")["KeyCount"], 1)
        own, other = Client(), Client()
        own.force_login(self.a)
        other.force_login(self.b)
        self.assertEqual(own.get(reverse("platform:org_logo", args=[org.pk])).status_code, 200)
        self.assertEqual(other.get(reverse("platform:org_logo", args=[org.pk])).status_code, 404)

    def test_storage_migrate_is_a_dry_run_by_default_and_needs_owner_approval_to_copy(self):
        media = tempfile.mkdtemp()
        with override_settings(FILE_STORAGE_BACKEND="local", MEDIA_ROOT=media):
            org = Organization.objects.get(pk=self.org_a.pk)
            (Path(media) / "org_logos").mkdir()
            (Path(media) / "org_logos" / "old.png").write_bytes(png())
            Organization.objects.filter(pk=org.pk).update(logo="org_logos/old.png")
            out = io.StringIO()
            call_command("storage_migrate", stdout=out)
            self.assertIn("DRY RUN", out.getvalue())
        with override_settings(MEDIA_ROOT=media):
            with self.assertRaisesMessage(Exception, "--owner-approved"):
                call_command("storage_migrate", execute=True, stdout=io.StringIO())
            self.assertEqual(self.s3.list_objects_v2(Bucket="gwx-test").get("KeyCount", 0), 0)      # nothing was uploaded
            call_command("storage_migrate", execute=True, owner_approved=True, stdout=io.StringIO())
            self.assertEqual(self.s3.list_objects_v2(Bucket="gwx-test", Prefix="org_logos/")["KeyCount"], 1)
            self.assertTrue((Path(media) / "org_logos" / "old.png").exists())                      # the local copy is never deleted
