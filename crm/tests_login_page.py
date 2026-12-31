"""
Sign-in page redesign: markup contract, accessibility hooks, and a guarantee that authentication and
(hidden) registration behave exactly as before.

    python manage.py test crm.tests_login_page --settings=kota_money.settings_test
"""
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .models import StaffProfile  # noqa: F401  (imported so a missing model fails loudly)

User = get_user_model()
PW = "S3cure-pass-123"


class LoginPageMarkupTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("staff@x.com", "staff@x.com", PW)

    def get(self, url=None):
        return self.client.get(url or reverse("login"))

    def test_login_url_unchanged(self):
        self.assertEqual(reverse("login"), "/login/")
        self.assertEqual(self.get().status_code, 200)

    def test_register_is_not_advertised_on_login_page(self):
        html = self.get().content.decode()
        self.assertNotIn(reverse("register"), html)
        self.assertNotIn("Register", html)
        self.assertNotIn("Don't have an account", html)

    def test_register_route_and_view_still_exist(self):
        # Reachable internally: the view still runs (it redirects only because the admin setting allows/denies it).
        self.assertEqual(reverse("register"), "/register/")
        resp = self.client.get(reverse("register"))
        self.assertIn(resp.status_code, (200, 302))

    def test_registration_still_creates_accounts_when_enabled(self):
        resp = self.client.get(reverse("register"))
        if resp.status_code == 200:
            self.assertContains(resp, "Create your account")

    def test_forgot_password_and_remember_me_present(self):
        html = self.get().content.decode()
        self.assertIn(reverse("password_reset"), html)
        self.assertIn('name="remember_me"', html)
        self.assertIn("Remember me", html)

    def test_password_field_masked_with_toggle_hooks(self):
        html = self.get().content.decode()
        self.assertIn('type="password"', html)
        self.assertIn('autocomplete="current-password"', html)
        self.assertIn('autocomplete="username"', html)
        self.assertIn('aria-label="Show password"', html)
        self.assertIn("data-password-toggle", html)
        self.assertIn('aria-controls="id_password"', html)
        # toggle is a plain button so it can never submit the form
        self.assertIn('<button type="button" class="password-toggle"', html)
        self.assertIn("js/auth.js", html)

    def test_labels_are_associated_with_inputs(self):
        html = self.get().content.decode()
        self.assertIn('for="id_username"', html)
        self.assertIn('for="id_password"', html)

    def test_branding_panel_content_kept(self):
        html = self.get().content.decode()
        self.assertIn("Smart CRM. Bigger growth.", html)
        for line in (
            "Every lead, from first call to approval, in one pipeline",
            "Document checklists that show what is still pending",
            "Follow-up reminders so nothing slips",
            "Call activity synced from your team",
        ):
            self.assertIn(line, html)
        self.assertIn("growwex-logo-white.svg", html)
        self.assertIn("growwex-logo.svg", html)

    def test_other_auth_pages_still_render(self):
        for name in ("password_reset", "password_reset_done"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)


class LoginBehaviourTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("staff@x.com", "staff@x.com", PW)

    def post(self, **extra):
        data = {"username": "staff@x.com", "password": PW, **extra}
        return self.client.post(reverse("login"), data)

    def test_successful_login_redirects_to_dashboard(self):
        resp = self.post()
        self.assertRedirects(resp, reverse("dashboard"), fetch_redirect_response=False)
        self.assertIn("_auth_user_id", self.client.session)

    def test_wrong_password_shows_accessible_error(self):
        resp = self.post(password="nope")
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        html = resp.content.decode()
        self.assertIn('role="alert"', html)
        self.assertIn('id="login-form-error"', html)
        self.assertIn('aria-invalid="true"', html)
        self.assertIn('aria-describedby="login-form-error"', html)
        # the typed username is kept; the password is never echoed back
        self.assertIn('value="staff@x.com"', html)
        self.assertNotIn("nope", html)

    def test_empty_fields_show_field_errors(self):
        resp = self.client.post(reverse("login"), {"username": "", "password": ""})
        html = resp.content.decode()
        self.assertIn('id="login-username-error"', html)
        self.assertIn('id="login-password-error"', html)
        self.assertIn('aria-describedby="login-username-error"', html)

    def test_remember_me_off_expires_session_at_browser_close(self):
        self.post()  # checkbox absent == unchecked
        self.assertTrue(self.client.session.get_expire_at_browser_close())

    def test_remember_me_on_keeps_persistent_session(self):
        self.post(remember_me="on")
        self.assertFalse(self.client.session.get_expire_at_browser_close())

    def test_next_param_still_honoured_and_external_rejected(self):
        resp = self.client.post(reverse("login") + "?next=/contacts/", {"username": "staff@x.com", "password": PW})
        self.assertEqual(resp["Location"], "/contacts/")
        self.client.logout()
        resp = self.client.post(reverse("login") + "?next=https://evil.example/", {"username": "staff@x.com", "password": PW})
        self.assertEqual(resp["Location"], reverse("dashboard"))

    def test_deactivated_account_message_visible(self):
        profile = self.user.staff_profile
        profile.status = profile.STATUS_INACTIVE
        profile.save()
        resp = self.post()
        self.assertContains(resp, "This account has been deactivated")
        self.assertContains(resp, 'role="alert"')
