"""Stage 5: redesigned auth pages keep working against the real backend."""
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import DemoRequest, Organization

User = get_user_model()
OLD, NEW = "Old-pass-word-91!", "New-pass-word-72!"
DEMO = {"full_name": "Asha Verma", "company": "Verma Loans", "email": "Asha@Example.com", "mobile": "+91 98765 43210", "city": "Kota",
        "category": "DSA", "employees": 4, "monthly_leads": 80, "requirements": "Follow-ups"}


@override_settings(ATTENDANCE_ENFORCED=False, AUTH_THROTTLE_ENABLED=False)
class Stage5Tests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("asha", password=OLD)

    def test_login_page_has_real_actions_and_public_metadata(self):
        r = self.client.get(reverse("login"))
        for text in (f'href="{reverse("request_demo")}"', f'href="{reverse("password_reset")}"', 'rel="canonical"', "data-password-toggle"):
            self.assertContains(r, text)

    def test_remember_me_controls_session_expiry(self):
        for remember, expect_browser_close in ((False, True), (True, False)):
            c = Client()
            data = {"username": "asha", "password": OLD}
            if remember:
                data["remember_me"] = "on"
            self.assertEqual(c.post(reverse("login"), data).status_code, 302)
            self.assertEqual(c.session.get_expire_at_browser_close(), expect_browser_close)

    def test_login_and_demo_forms_enforce_csrf(self):
        c = Client(enforce_csrf_checks=True)
        self.assertEqual(c.post(reverse("login"), {"username": "asha", "password": OLD}).status_code, 403)
        self.assertEqual(c.post(reverse("request_demo"), DEMO).status_code, 403)

    def test_demo_request_is_pending_and_creates_no_access(self):
        orgs, users = Organization.objects.count(), User.objects.count()
        r = self.client.post(reverse("request_demo"), DEMO)
        row = DemoRequest.objects.get()
        self.assertContains(r, row.ref)
        self.assertEqual((row.status, row.mobile, row.email), ("pending", "9876543210", "asha@example.com"))
        self.assertEqual((Organization.objects.count(), User.objects.count()), (orgs, users))

    def test_demo_errors_are_linked_to_fields_and_honeypot_blocks(self):
        r = self.client.post(reverse("request_demo"), {**DEMO, "mobile": "123"})
        self.assertContains(r, 'aria-describedby="id_mobile_error"')
        self.assertContains(r, 'id="id_mobile_error"')
        self.client.post(reverse("request_demo"), {**DEMO, "website": "http://spam"})
        self.assertFalse(DemoRequest.objects.exists())

    def test_password_change_needs_old_password_and_ends_other_sessions(self):
        mine, other = Client(), Client()
        mine.force_login(self.user)
        other.force_login(self.user)
        url = reverse("password_change")
        mine.post(url, {"old_password": "wrong", "new_password1": NEW, "new_password2": NEW})
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD))
        self.assertEqual(mine.post(url, {"old_password": OLD, "new_password1": NEW, "new_password2": NEW}).status_code, 302)
        self.assertEqual(mine.get(url).status_code, 200)
        self.assertEqual(other.get(url).status_code, 302)

    def test_password_change_requires_login(self):
        r = self.client.get(reverse("password_change"))
        self.assertIn(reverse("login"), r["Location"])

    def test_reset_response_does_not_reveal_accounts(self):
        a = self.client.post(reverse("password_reset"), {"email": "nobody@example.com"})
        self.user.email = "real@example.com"
        self.user.save()
        b = self.client.post(reverse("password_reset"), {"email": "real@example.com"})
        self.assertEqual((a.status_code, a["Location"]), (b.status_code, b["Location"]))
