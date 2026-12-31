"""
Engage AI Phase 01 tests: access control, attendance gate (no bypass), SEO/noindex, catalogue, workspace shell.

NOT YET EXECUTED: written without a Django runtime. Run with
    python manage.py test engage --settings=kota_money.settings_test
before deploying.
"""
from unittest import mock
from xml.dom import minidom

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from crm import permissions as catalog
from crm.models import Attendance
from crm.tests_attendance import Clock, at

User = get_user_model()
TODAY = at(12).date()


def grant(user, *codes):
    for code in codes:
        user.user_permissions.add(Permission.objects.get(content_type__app_label="crm", codename=code))
    # permission caches live on the instance; refetch so has_perm sees the grant
    return User.objects.get(pk=user.pk)


@override_settings(ATTENDANCE_WEEKLY_OFF_WEEKDAY=None)
class EngageBase(TestCase):
    def setUp(self):
        clock = Clock(at(12))
        clock.__enter__()
        self.addCleanup(clock.__exit__, None, None, None)
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True, is_staff=True)
        self.staff = User.objects.create_user("rahul", password="pw", first_name="Rahul")
        Attendance.objects.create(user=self.staff, work_date=TODAY, start_time=at(10, 0))
        self.admin_c, self.staff_c = Client(), Client()
        self.admin_c.force_login(self.admin)
        self.staff_c.force_login(self.staff)

    def login_staff_with(self, *codes):
        user = grant(self.staff, *codes)
        c = Client()
        c.force_login(user)
        return c


class AccessTests(EngageBase):
    def test_anonymous_is_sent_to_login(self):
        r = Client().get(reverse("engage:overview"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("login"), r["Location"])

    def test_staff_without_permission_gets_403_everywhere(self):
        for url in (reverse("engage:overview"), reverse("engage:design_system"),
                    reverse("engage:module", kwargs={"slug": "whatsapp-campaigns"})):
            self.assertEqual(self.staff_c.get(url).status_code, 403, url)

    def test_permission_alone_opens_the_workspace(self):
        c = self.login_staff_with("engage_view")
        self.assertEqual(c.get(reverse("engage:overview")).status_code, 200)
        self.assertEqual(c.get(reverse("engage:design_system")).status_code, 200)

    def test_admin_opens_workspace(self):
        r = self.admin_c.get(reverse("engage:overview"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Growwex Engage AI")

    def test_admin_only_areas_need_engage_manage(self):
        c = self.login_staff_with("engage_view")
        for slug in ("settings", "integrations"):
            url = reverse("engage:module", kwargs={"slug": slug})
            self.assertEqual(c.get(url).status_code, 403, slug)
            self.assertEqual(self.admin_c.get(url).status_code, 200, slug)
        c2 = self.login_staff_with("engage_manage")
        self.assertEqual(c2.get(reverse("engage:module", kwargs={"slug": "settings"})).status_code, 200)

    def test_admin_only_links_hidden_from_members(self):
        c = self.login_staff_with("engage_view")
        html = c.get(reverse("engage:overview")).content.decode()
        self.assertNotIn(reverse("engage:module", kwargs={"slug": "settings"}), html)
        self.assertNotIn(reverse("engage:module", kwargs={"slug": "integrations"}), html)

    def test_unknown_page_is_404(self):
        self.assertEqual(self.admin_c.get("/engage/not-a-real-page/").status_code, 404)

    def test_planned_pages_say_they_are_not_built(self):
        for slug in ("whatsapp-campaigns", "chatbots", "workflow-builder", "analytics"):
            r = self.admin_c.get(reverse("engage:module", kwargs={"slug": slug}))
            self.assertContains(r, "is planned")
            self.assertContains(r, "nothing here works")


class AttendanceGateTests(EngageBase):
    def test_staff_with_permission_but_no_active_day_is_redirected(self):
        Attendance.objects.all().delete()
        c = self.login_staff_with("engage_view")
        r = c.get(reverse("engage:overview"))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], reverse("attendance"))

    def test_admin_is_never_gated_like_the_crm(self):
        Attendance.objects.all().delete()
        self.assertEqual(self.admin_c.get(reverse("engage:overview")).status_code, 200)

    def test_engage_urls_are_not_on_the_attendance_allow_list(self):
        from crm.middleware import ALLOWED_URL_NAMES
        for name in ("overview", "design_system", "module"):
            self.assertNotIn(name, ALLOWED_URL_NAMES)


class WorkspaceShellTests(EngageBase):
    def test_sidebar_has_every_required_entry(self):
        html = self.admin_c.get(reverse("engage:overview")).content.decode()
        for label in ("Overview", "WhatsApp", "Email", "AI Studio", "Automation", "Management",
                      "WhatsApp Cloud API", "WhatsApp Template Manager", "WhatsApp Campaigns", "CRM Follow-up Reminders",
                      "WhatsApp Unified Inbox", "Email Marketing", "Email Inbox", "Rule-Based Chatbot", "Agentic AI",
                      "Adaptive AI", "Knowledge Base", "Workflow Builder", "AI Workflow Generator", "Templates Library",
                      "Analytics", "Integrations", "Settings"):
            self.assertIn(label, html, label)

    def test_planned_modules_are_marked(self):
        html = self.admin_c.get(reverse("engage:overview")).content.decode()
        self.assertIn("Soon", html)
        self.assertIn("Coming soon", html)

    def test_overview_does_not_invent_numbers(self):
        r = self.admin_c.get(reverse("engage:overview"))
        live = [k["key"] for k in r.context["kpis"] if k["state"] == "live"]
        self.assertEqual(live, ["contacts"])  # every other KPI is Coming soon until its module exists

    def test_theme_script_and_switcher_present(self):
        html = self.admin_c.get(reverse("engage:overview")).content.decode()
        self.assertIn("engage.theme", html)
        self.assertIn('data-eg-theme="dark"', html)
        self.assertIn("Back to Growwex CRM", html)

    def test_static_assets_resolve(self):
        from django.contrib.staticfiles import finders
        for path in ("engage/css/engage.css", "engage/js/engage.js", "img/icons.svg",
                     "img/growwex-logo.svg", "img/growwex-logo-white.svg", "img/growwex-mark.svg"):
            self.assertIsNotNone(finders.find(path), path)

    def test_dark_theme_is_scoped_to_engage(self):
        from django.contrib.staticfiles import finders
        crm_css = open(finders.find("css/style.css"), encoding="utf-8").read()
        self.assertNotIn('data-theme="dark"', crm_css)
        self.assertNotIn("engage.theme", self.admin_c.get(reverse("dashboard")).content.decode())

    def test_logout_still_works_from_engage_menu(self):
        html = self.admin_c.get(reverse("engage:overview")).content.decode()
        self.assertIn(f'action="{reverse("logout")}"', html)


class CrmSwitcherTests(EngageBase):
    def test_crm_sidebar_shows_switcher_only_with_permission(self):
        engage_url = reverse("engage:overview")
        self.assertIn(engage_url, self.admin_c.get(reverse("dashboard")).content.decode())
        self.assertNotIn(engage_url, self.staff_c.get(reverse("dashboard")).content.decode())
        c = self.login_staff_with("engage_view")
        self.assertIn(engage_url, c.get(reverse("dashboard")).content.decode())


class CatalogueTests(TestCase):
    def test_new_permissions_exist(self):
        self.assertIn("engage_view", catalog.ALL_CODES)
        self.assertIn("engage_manage", catalog.ALL_CODES)
        self.assertIn("engage", catalog.MODULE_LABELS)

    def test_manage_is_critical_and_management_level(self):
        self.assertIn("engage_manage", catalog.CRITICAL_CODES)
        self.assertIn("engage_manage", catalog.MANAGEMENT_CODES)
        self.assertNotIn("engage_view", catalog.CRITICAL_CODES)

    def test_no_default_role_is_granted_engage_automatically(self):
        for key, d in catalog.DEFAULT_ROLES.items():
            self.assertFalse({"engage_view", "engage_manage"} & set(d["perms"]), key)

    def test_permission_rows_were_created_by_migrate(self):
        self.assertTrue(Permission.objects.filter(content_type__app_label="crm", codename="engage_view").exists())
        self.assertTrue(Permission.objects.filter(content_type__app_label="crm", codename="engage_manage").exists())


class SeoTests(EngageBase):
    def test_private_pages_are_noindex_by_header_and_meta(self):
        r = self.admin_c.get(reverse("engage:overview"))
        self.assertIn("noindex", r["X-Robots-Tag"])
        self.assertContains(r, '<meta name="robots" content="noindex, nofollow, noarchive">')

    def test_login_and_crm_pages_are_noindex_too(self):
        self.assertIn("noindex", Client().get(reverse("login"))["X-Robots-Tag"])
        self.assertIn("noindex", self.admin_c.get(reverse("dashboard"))["X-Robots-Tag"])

    def test_robots_txt_blocks_everything_private(self):
        r = Client().get("/robots.txt")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"].split(";")[0], "text/plain")
        self.assertIn("Disallow: /", r.content.decode())
        self.assertNotIn("X-Robots-Tag", r)

    def test_sitemap_is_valid_xml_and_lists_no_private_url(self):
        r = Client().get("/sitemap.xml")
        self.assertEqual(r.status_code, 200)
        doc = minidom.parseString(r.content)
        self.assertEqual(doc.documentElement.tagName, "urlset")
        self.assertEqual(len(doc.getElementsByTagName("url")), 0)

    def test_public_page_registry_builds_full_metadata(self):
        from django.test import RequestFactory
        from engage import seo
        req = RequestFactory().get("/pricing/?utm=x")
        meta = seo.build_meta(req, title="Pricing", description="Plans", schema={"@type": "WebPage", "name": "</script>"})
        self.assertTrue(meta["canonical"].endswith("/pricing/"))
        self.assertEqual(meta["title"], "Pricing | Growwex")
        self.assertNotIn("</script>", str(meta["schema_json"]))

    def test_registered_public_page_is_listed_allowed_and_indexable(self):
        from engage import seo
        page = seo.PublicPage("/pricing/", "Pricing", "Plans", lastmod="2026-11-01")
        with mock.patch.object(seo, "PUBLIC_PAGES", (page,)):
            self.assertIn("Allow: /pricing/", Client().get("/robots.txt").content.decode())
            self.assertIn("/pricing/", Client().get("/sitemap.xml").content.decode())
