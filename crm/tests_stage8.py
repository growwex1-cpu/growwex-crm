"""Stage 8: the floating quick add is the one way in; no gradients anywhere."""
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

ROOT = Path(settings.BASE_DIR)


@override_settings(ATTENDANCE_ENFORCED=False, ORG_ADMIN_MFA_REQUIRED=False)
class Stage8Tests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("boss", password="pw", is_superuser=True))

    def test_no_standalone_add_links_on_dashboard_or_lists(self):
        for name in ("dashboard", "all_leads", "my_leads", "contacts"):
            html = self.client.get(reverse(name)).content.decode()
            for target in ("lead_create", "contact_create"):
                self.assertNotIn(f'href="{reverse(target)}"', html, (name, target))
                self.assertIn(f'data-qa-open="{reverse(target)}?embed=1"', html, (name, target))

    def test_creation_routes_still_exist(self):
        for name in ("lead_create", "contact_create"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_button_files_load_only_with_the_button(self):
        self.assertContains(self.client.get(reverse("dashboard")), "js/quick_add.js")
        self.client.force_login(get_user_model().objects.create_user("plain", password="pw"))
        with mock.patch("crm.rbac.effective_codenames", return_value=set()):      # a role holding nothing
            self.assertNotContains(self.client.get(reverse("dashboard")), "js/quick_add.js")

    def test_no_gradients_in_templates_or_stylesheets(self):
        files = [*ROOT.glob("static/**/*.css"), *ROOT.glob("templates/**/*.html")]
        self.assertEqual([str(f.relative_to(ROOT)) for f in files if re.search(r"(linear|radial|conic)-gradient\(", f.read_text(errors="ignore"))], [])
