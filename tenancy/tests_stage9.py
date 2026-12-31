"""Stage 9 regressions. These run WITHOUT the test runner's default organisation, exactly like a real request."""
import re
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .context import organization_context, platform_scope
from .models import Organization, OrganizationMembership, PlatformOwner

User = get_user_model()
PW, NEW = "Old-pass-word-91!", "New-pass-word-72!"


@override_settings(ATTENDANCE_ENFORCED=False, ORG_ADMIN_MFA_REQUIRED=False, AUTH_THROTTLE_ENABLED=False, AUTH_EMAIL_ASYNC=False)
class NoDefaultOrganisationTests(TestCase):
    tenancy_no_default_org = True

    def setUp(self):
        self.org = Organization.objects.create(name="Second Org", slug="second-org", lead_prefix="SO")
        with organization_context(self.org):
            self.user = User.objects.create_user("meera", email="meera@example.com", password=PW)
            profile = self.user.staff_profile
            profile.email_verified, profile.email_verified_at = True, timezone.now()
            profile.save()

    def _reset_link(self):
        sent = {}
        with mock.patch("crm.auth_tokens._post_signed", side_effect=lambda event, payload: (sent.update(payload) or True, "")):
            r = self.client.post(reverse("password_reset"), {"email": "meera@example.com"})
        self.assertRedirects(r, reverse("password_reset_done"), fetch_redirect_response=False)
        return re.search(r"/password-reset/confirm/[^/]+/", sent["link"]).group(0)

    def test_forgot_password_works_end_to_end_for_a_real_account(self):
        link = self._reset_link()
        self.assertContains(self.client.get(link), "Set a new password")
        r = self.client.post(link, {"new_password1": NEW, "new_password2": NEW})
        self.assertRedirects(r, reverse("password_reset_complete"), fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW))
        self.assertContains(self.client.get(link), "Link expired")          # single use

    def test_unknown_and_known_email_look_the_same_and_bad_links_are_safe(self):
        r = self.client.post(reverse("password_reset"), {"email": "nobody@example.com"})
        self.assertEqual((r.status_code, r["Location"]), (302, reverse("password_reset_done")))
        self.assertContains(self.client.get(reverse("password_reset_confirm", args=["x" * 40])), "Link expired")
        self.assertEqual(self.client.get(reverse("email_verify", args=["y" * 40])).status_code, 200)

    def test_register_does_not_crash_or_create_accounts(self):
        before = User.objects.count()
        for r in (self.client.get(reverse("register")), self.client.post(reverse("register"), {"email": "x@y.com"})):
            self.assertRedirects(r, reverse("login"), fetch_redirect_response=False)
        self.assertEqual(User.objects.count(), before)

    def test_owner_without_organisation_is_redirected_not_crashed(self):
        with platform_scope():
            owner = User.objects.create_user("boss", password=PW, is_superuser=True)
            OrganizationMembership.objects.filter(user=owner).delete()
            PlatformOwner.objects.all().delete()
            PlatformOwner.objects.create(user=owner)
        with override_settings(PLATFORM_OWNER_MFA_REQUIRED=False):
            c = Client()
            c.force_login(owner)
            for name in ("dashboard", "all_leads", "contacts", "staff_list", "segment_list", "settings_page", "role_list"):
                r = c.get(reverse(name))
                self.assertRedirects(r, reverse("platform:overview"), fetch_redirect_response=False, msg_prefix=name)
            self.assertEqual(c.post(reverse("staff_add"), {}).status_code, 403)
            self.assertEqual(c.get(reverse("platform:overview")).status_code, 200)

    def test_email_verification_link_works_when_signed_out(self):
        from crm import auth_tokens
        from crm.models import AuthToken
        with organization_context(self.org):
            profile = self.user.staff_profile
            profile.email_verified = False
            profile.save()
        _, raw = auth_tokens.issue_token(self.user, AuthToken.PURPOSE_VERIFY_EMAIL, self.user.email)
        url = reverse("email_verify", args=[raw])
        self.assertContains(self.client.get(url), "meera@example.com")
        self.assertEqual(self.client.post(url).status_code, 200)
        with organization_context(self.org):
            profile.refresh_from_db()
        self.assertTrue(profile.email_verified)

    def test_link_issued_from_another_organisation_is_filed_with_the_account(self):
        """Demo approval: the Super Admin (a different organisation) issues the new admin's set-password link."""
        from crm import auth_tokens
        from crm.models import AuthToken
        other = Organization.objects.create(name="Owner Org", slug="owner-org", lead_prefix="OO")
        with organization_context(other):
            _, raw = auth_tokens.issue_token(self.user, AuthToken.PURPOSE_PASSWORD_RESET, self.user.email)
        self.assertEqual(auth_tokens.token_org(raw).pk, self.org.pk)
        self.assertContains(self.client.get(reverse("password_reset_confirm", args=[raw])), "Set a new password")
