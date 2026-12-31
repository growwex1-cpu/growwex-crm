"""Stage 6: unified workspace switcher. Visibility AND access are decided on the server."""
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Organization, PlatformOwner
from .services import create_org_admin

User = get_user_model()


@override_settings(PLATFORM_OWNER_MFA_REQUIRED=False, ORG_ADMIN_MFA_REQUIRED=False, ATTENDANCE_ENFORCED=False)
class WorkspaceSwitcherTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.first()
        PlatformOwner.objects.all().delete()
        self.owner = User.objects.create_user("mainadmin", password="pw-Long-91!", is_superuser=True)
        PlatformOwner.objects.create(user=self.owner)
        self.org_admin, _ = create_org_admin(self.org, "orgboss", "o@example.com", "Org")
        self.staff = User.objects.create_user("plainstaff", password="pw-Long-91!")

    def keys(self, user, url=None):
        self.client.force_login(user)
        r = self.client.get(url or reverse("dashboard"))
        self.assertEqual(r.status_code, 200)
        data = r.context["workspaces"]
        return [i["key"] for i in data["items"]], data["current"]["key"]

    def test_visibility_by_role(self):
        self.assertIn("platform", self.keys(self.owner)[0])
        self.assertNotIn("platform", self.keys(self.org_admin)[0])
        self.assertNotIn("platform", self.keys(self.staff)[0])
        self.assertEqual("engage" in self.keys(self.staff)[0], self.staff.has_perm("crm.engage_view"))
        self.assertNotContains(self.client.get(reverse("dashboard")), "/workspace/platform/")

    def test_switching_goes_to_real_dashboards_and_keeps_the_session(self):
        self.client.force_login(self.owner)
        before = self.client.session["_auth_user_id"]
        for key, target in (("crm", "dashboard"), ("engage", "engage:overview"), ("platform", "platform:overview")):
            r = self.client.get(reverse("workspace_go", args=[key]))
            if r.status_code == 403:                 # package without Engage: an explicit refusal, never a redirect elsewhere
                self.assertContains(r, "does not include Engage AI", status_code=403)
                continue
            self.assertRedirects(r, reverse(target), fetch_redirect_response=False)
        self.assertEqual(self.client.session["_auth_user_id"], before)

    def test_current_workspace_follows_the_url(self):
        self.assertEqual(self.keys(self.owner)[1], "crm")
        self.assertEqual(self.keys(self.owner, reverse("contacts"))[1], "crm")
        self.assertEqual(self.keys(self.owner, reverse("platform:overview"))[1], "platform")
        self.assertEqual(self.keys(self.owner, reverse("ops_dashboard"))[1], "platform")
        r = self.client.get(reverse("engage:overview"))
        if r.status_code == 200:
            self.assertEqual(r.context["workspaces"]["current"]["key"], "engage")

    def test_unauthorised_switching_and_direct_urls(self):
        for user in (self.org_admin, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("workspace_go", args=["platform"])).status_code, 403)
            self.assertEqual(self.client.get(reverse("platform:overview")).status_code, 403)
        self.assertEqual(self.client.get(reverse("workspace_go", args=["nonsense"])).status_code, 404)
        self.client.logout()
        r = self.client.get(reverse("workspace_go", args=["crm"]))
        self.assertIn(reverse("login"), r["Location"])

    def test_engage_needs_the_permission(self):
        self.client.force_login(self.staff)
        if not self.staff.has_perm("crm.engage_view"):
            self.assertEqual(self.client.get(reverse("workspace_go", args=["engage"])).status_code, 403)
            self.assertEqual(self.client.get(reverse("engage:overview")).status_code, 403)

    def test_organisation_context_is_unchanged_by_switching(self):
        self.client.force_login(self.org_admin)
        self.client.get(reverse("workspace_go", args=["crm"]))
        r = self.client.get(reverse("dashboard"))
        self.assertEqual(r.context["tn_org"].pk, self.org.pk)

    def test_old_sidebar_button_is_gone_and_switcher_is_on_every_shell(self):
        self.client.force_login(self.owner)
        for url in (reverse("dashboard"), reverse("platform:overview")):
            html = self.client.get(url).content.decode()
            sidebar = html.split('id="sidebar"', 1)[1].split("</aside>", 1)[0]
            self.assertNotIn(reverse("engage:overview"), sidebar)
            self.assertEqual(html.count('class="ws-trigger"'), 1)
