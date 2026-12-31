"""Stage 3: one integrated Super Admin experience inside the CRM shell."""
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Organization, PlatformOwner
from .services import create_org_admin

User = get_user_model()
PAGES = ["overview", "organisations", "users", "subscriptions", "packages", "demos", "prices", "coupons",
         "finance", "payments", "activity", "settings", "security"]


@override_settings(PLATFORM_OWNER_MFA_REQUIRED=False, ATTENDANCE_ENFORCED=False, SECURE_SSL_REDIRECT=False)
class IntegratedSuperAdminTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.first()
        PlatformOwner.objects.all().delete()
        self.owner = User.objects.create_user("mainadmin", password="Owner-pass-1!", is_superuser=True)
        PlatformOwner.objects.create(user=self.owner)
        self.org_admin, _ = create_org_admin(self.org, "orgboss", "o@example.com", "Org")
        self.staff = User.objects.create_user("plainstaff", password="Staff-pass-1!")

    def test_owner_gets_every_page_inside_the_crm_shell(self):
        self.client.force_login(self.owner)
        for name in PAGES:
            r = self.client.get(reverse(f"platform:{name}"))
            self.assertEqual(r.status_code, 200, name)
            self.assertContains(r, 'class="app-shell"')
            self.assertContains(r, "css/style.css")
            self.assertNotContains(r, "pf-side")
            html = r.content.decode()
            for other in PAGES:      # each menu entry exactly once in the sidebar
                sidebar = html.split('id="sidebar"', 1)[1].split("</aside>", 1)[0]
                self.assertEqual(sidebar.count(f'href="{reverse("platform:" + other)}"'), 1, (name, other))

    def test_owner_keeps_crm_and_sees_operations(self):
        self.client.force_login(self.owner)
        r = self.client.get("/", follow=True)
        self.assertContains(r, "Platform Management")
        self.assertContains(r, f'href="{reverse("ops_dashboard")}"')
        for name in ("lead_create", "contact_create", "followups", "staff_list"):
            self.assertIn(self.client.get(reverse(name)).status_code, (200, 302), name)

    def test_org_admin_and_staff_are_refused_and_see_no_platform_menu(self):
        for user in (self.org_admin, self.staff):
            self.client.force_login(user)
            for name in PAGES:
                self.assertEqual(self.client.get(reverse(f"platform:{name}")).status_code, 403, (user.username, name))
            self.assertIn(self.client.get(reverse("ops_dashboard")).status_code, (302, 403))
            page = self.client.get("/", follow=True)
            self.assertNotIn(b"Platform Management", page.content)
            self.assertNotIn(b'href="/platform/', page.content)

    def test_stale_session_cannot_run_sensitive_posts(self):
        self.client.force_login(self.owner)
        urls = [reverse("platform:finance"), reverse("platform:prices"), reverse("platform:coupons"),
                reverse("platform:organisation_users", args=[self.org.pk]),
                reverse("platform:finance_reverse", args=[1]), reverse("platform:price_toggle", args=[1]),
                reverse("platform:coupon_toggle", args=[1]), reverse("platform:demo_decide", args=[1, "approve"])]
        before = User.objects.count()
        for url in urls:
            r = self.client.post(url, {"username": "intruder", "email": "i@example.com", "first_name": "I"})
            self.assertEqual(r.status_code, 302, url)
            self.assertIn(reverse("platform:reauth"), r["Location"], url)
        self.assertEqual(User.objects.count(), before)

    def test_blocked_post_returns_to_the_referring_page(self):
        self.client.force_login(self.owner)
        r = self.client.post(reverse("platform:price_toggle", args=[1]), HTTP_REFERER="http://testserver/platform/pricing/")
        self.assertTrue(r["Location"].endswith("?next=/platform/pricing/"), r["Location"])
        r = self.client.post(reverse("platform:price_toggle", args=[1]), HTTP_REFERER="https://evil.example/x")
        self.assertNotIn("evil", r["Location"])

    def test_promote_command_is_idempotent_and_refuses_a_second_owner(self):
        call_command("promote_platform_owner", "mainadmin", verbosity=0)
        self.assertEqual(PlatformOwner.objects.count(), 1)
        with self.assertRaises(CommandError):
            call_command("promote_platform_owner", "plainstaff")
        self.assertEqual(PlatformOwner.objects.count(), 1)
