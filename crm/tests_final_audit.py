"""
Regression tests from the final QA audit.

    python manage.py test crm.tests_final_audit --settings=kota_money.settings_test

1. Mark Done is only offered where the POST would be accepted (role holds followups_complete AND may edit the record).
2. Navigation (sidebar + phone bottom nav) only links to pages the role may open; Contacts is in the bottom nav.
3. The phone login card centres its logo.
"""
import re
from pathlib import Path

from django.test import TestCase
from django.urls import reverse

from . import followups
from .tests_followups import FAST, TODAY, contact, lead, login
from .tests_roles_permissions import custom_role, person

EDIT = ["leads_view", "leads_edit", "contacts_view", "contacts_edit", "followups_view"]


def bottom_nav(response):
    html = response.content.decode()
    m = re.search(r'<nav class="bottom-nav".*?</nav>', html, re.S)
    assert m, "bottom nav not rendered"
    return m.group(0)


@FAST
class MarkDonePermissionGateTests(TestCase):
    def test_button_hidden_and_post_refused_without_followups_complete(self):
        u = person("nocomplete", custom_role("Edit no complete", EDIT))
        c = contact(u, "ContactX", days=0)
        l = lead(u, "LeadX", days=0)
        cl = login(u)
        for page in (reverse("dashboard"), reverse("followups")):
            html = cl.get(page).content.decode()
            self.assertNotIn("Mark done", html, page)
        for kind, obj in (("contact", c), ("lead", l)):
            resp = cl.post(reverse("followup_complete", args=[kind, obj.pk]))
            self.assertEqual(resp.status_code, 403)
            obj.refresh_from_db()
            self.assertEqual(obj.followup_status, followups.PENDING)

    def test_button_shown_and_post_works_with_followups_complete(self):
        u = person("cancomplete", custom_role("Edit + complete", EDIT + ["followups_complete"]))
        c = contact(u, "ContactY", days=0)
        cl = login(u)
        self.assertContains(cl.get(reverse("dashboard")), "Mark done")
        self.assertContains(cl.get(reverse("followups")), "Mark done")
        resp = cl.post(reverse("followup_complete", args=["contact", c.pk]))
        self.assertEqual(resp.status_code, 302)
        c.refresh_from_db()
        self.assertEqual(c.followup_status, followups.DONE)

    def test_contact_followup_appears_on_dashboard_and_not_interested_leaves(self):
        u = person("seller", "sales_executive")
        c = contact(u, "Shown Contact", days=0)
        gone = contact(u, "Hidden Contact", days=0, status="not_interested")
        cl = login(u)
        html = cl.get(reverse("dashboard")).content.decode()
        self.assertIn("Shown Contact", html)
        self.assertNotIn("Hidden Contact", html)


@FAST
class NavigationPermissionTests(TestCase):
    def test_bottom_nav_has_contacts_for_default_staff(self):
        u = person("navstaff", "sales_executive")
        nav = bottom_nav(login(u).get(reverse("dashboard")))
        self.assertIn(reverse("contacts"), nav)

    def test_bottom_nav_hides_pages_the_role_cannot_open(self):
        u = person("narrow", custom_role("Leads only", ["leads_view"]))
        cl = login(u)
        nav = bottom_nav(cl.get(reverse("dashboard")))
        for name in ("contacts", "followups", "calling_dashboard"):
            self.assertNotIn(reverse(name), nav, name)
            self.assertEqual(cl.get(reverse(name)).status_code, 403, name)


class LoginLogoCentringTests(TestCase):
    def test_card_logo_is_centred_in_css(self):
        css = (Path(__file__).resolve().parent.parent / "static" / "css" / "auth.css").read_text()
        logo_rule = re.search(r"\.auth-logo\s*\{([^}]*)\}", css).group(1)
        self.assertIn("margin-inline: auto", logo_rule)
        brand_rule = re.search(r"\.auth-brand\s*\{([^}]*)\}", css).group(1)
        self.assertIn("text-align: center", brand_rule)


@FAST
class LogoutIsPostOnlyTests(TestCase):
    def test_get_does_not_log_out_and_post_does(self):
        u = person("leaver", "sales_executive")
        cl = login(u)
        self.assertEqual(cl.get(reverse("logout")).status_code, 302)
        self.assertIn("_auth_user_id", cl.session)          # still signed in after GET
        self.assertEqual(cl.post(reverse("logout")).status_code, 302)
        self.assertNotIn("_auth_user_id", cl.session)       # signed out after POST

    def test_menu_uses_a_csrf_protected_form(self):
        u = person("leaver2", "sales_executive")
        html = login(u).get(reverse("dashboard")).content.decode()
        self.assertRegex(html, r'<form method="post" action="/logout/">')


@FAST
class ContactDeleteRedirectTests(TestCase):
    def test_protocol_relative_next_is_not_followed(self):
        u = person("deleter", custom_role("Del", ["contacts_view", "contacts_edit", "contacts_delete_all"]))
        c = contact(u, "Doomed")
        resp = login(u).post(reverse("contact_delete", args=[c.pk]), {"next": "//evil.example/x"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp["Location"], reverse("contacts"))

    def test_same_site_next_is_followed(self):
        u = person("deleter2", custom_role("Del2", ["contacts_view", "contacts_edit", "contacts_delete_all"]))
        c = contact(u, "Doomed2")
        resp = login(u).post(reverse("contact_delete", args=[c.pk]), {"next": "/contacts/?page=2"})
        self.assertEqual(resp["Location"], "/contacts/?page=2")
