"""Customer-facing branding: no "Kota Money" in anything a staff member or customer sees. Internal identifiers are deliberately excluded."""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase, TestCase

ROOT = Path(settings.BASE_DIR)
PATTERN = re.compile(r"kota\s*money|kotamoney", re.I)
# Internal identifiers / historical or third-party artefacts that must keep their old names (see docs/BRANDING_AND_COMPATIBILITY.md)
ALLOW_FILES = {"crm/migrations", "n8n_workflows", "scripts/build_lead_sync_workflow.py", "scripts/build_new_workflows.py"}


def _scan(dirs, suffixes):
    hits = []
    for d in dirs:
        for p in (ROOT / d).rglob("*"):
            if not p.is_file() or p.suffix not in suffixes:
                continue
            rel = p.relative_to(ROOT).as_posix()
            if any(rel.startswith(a) for a in ALLOW_FILES) or "/tests" in rel or rel.split("/")[-1].startswith("tests"):
                continue
            for n, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if PATTERN.search(line):
                    hits.append(f"{rel}:{n}")
    return hits


class CustomerFacingBrandingTests(SimpleTestCase):
    def test_templates_and_static_assets_have_no_old_brand(self):
        self.assertEqual(_scan(["templates", "static"], {".html", ".js", ".css", ".txt", ".svg"}), [])

    def test_python_strings_have_no_old_brand_outside_internal_identifiers(self):
        hits = _scan(["crm", "tenancy"], {".py"})
        # comments that explain *why* an internal identifier keeps its name are the only allowed mentions
        allowed = {h for h in hits if h.split(":")[0] in {"crm/models.py", "crm/forms.py"}}
        self.assertEqual(sorted(set(hits) - allowed), [])

    def test_phone_notification_text_is_growwex(self):
        from crm import staff_activity_api as a
        self.assertEqual(a.WARNING_TITLE, "Growwex Activity Warning")
        self.assertIn("Growwex CRM", a.WARNING_BODY)

    def test_export_file_prefix_is_growwex(self):
        src = (ROOT / "crm/views_contacts.py").read_text() + (ROOT / "crm/deferred.py").read_text()
        self.assertNotIn("kota-money-", src)

    def test_brand_context(self):
        from kota_money.context_processors import BRAND
        self.assertEqual((BRAND["name"], BRAND["product"]), ("Growwex", "Growwex CRM"))


class RenderedPagesBrandingTests(TestCase):
    def test_login_page_renders_growwex_only(self):
        r = self.client.get("/login/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("Growwex", html)
        self.assertIsNone(PATTERN.search(html))
