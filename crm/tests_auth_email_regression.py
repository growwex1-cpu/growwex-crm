"""
Run:  python manage.py test crm.tests_auth_email_regression --settings=kota_money.settings_test

Regression tests for the production report "I tick 'mark as verified', see 'Account details updated.', the page still says
'E-mail not verified', and verification / password-reset e-mails show Failed and never appear in n8n".

Root causes covered:
  1. templates/base.html wraps pages in {% with profile=request.user.staff_profile %}, which replaced the credentials view's own
     `profile` variable: the chip showed the SIGNED-IN admin's verification state, not the staff member's.
  2. Verification (Staff Welcome card) and reset (Password Reset card) used separate settings; one configured card was not enough.
  3. n8n's own answer ("bad signature", "link not allowed", ...) was discarded, the stored reason was never shown, and a reset for an
     unverified address was ignored without a trace.
"""
import io
import json
import pathlib
import re
from unittest import mock

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import auth_tokens, security_tokens as st, webhooks
from .models import AuthToken, StaffProfile, WebhookConfig

User = get_user_model()
SECRET_PATH = "path-token-s3cr3t-0123456789"
URL = f"https://n8n.example.com/webhook/growwex-auth-email-{SECRET_PATH}"
ENV = dict(N8N_WEBHOOK_KEY="hdr-key-abc", N8N_WEBHOOK_SECRET="sig-secret-xyz", N8N_AUTH_EMAIL_WEBHOOK_URL=URL, PUBLIC_BASE_URL="https://crm.example.com",
           AUTH_EMAIL_ASYNC=False, ATTENDANCE_ENFORCED=False, PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL=True)
CHIP = re.compile(r'id="email-verified-chip">([^<]+)<')


def make_user(username, email="", verified=False, role=StaffProfile.ROLE_STAFF, **kw):
    user = User.objects.create_user(username, email=email, password="Old-Passw0rd!x", **kw)
    profile, _ = StaffProfile.objects.get_or_create(user=user)
    profile.role, profile.email_verified = role, verified
    profile.save()
    return user


def answer(status, body=None):
    r = mock.Mock(status_code=status)
    if body is None:
        r.json.side_effect = ValueError("not json")
    else:
        r.json.return_value = body
    return r


@override_settings(**ENV)
class Base(TestCase):
    def setUp(self):
        # The signed-in admin's OWN e-mail is deliberately NOT verified: that is what exposed the template bug.
        self.admin = make_user("boss", "boss@example.com", verified=False, role=StaffProfile.ROLE_ADMIN, is_superuser=True, is_staff=True)
        self.target = make_user("rahul", "rahul@example.com", verified=False)
        for key in ("password_reset_email", "staff_welcome_email"):      # present from the migration seed; recreated if a flush removed them
            WebhookConfig.objects.get_or_create(key=key, defaults={"name": key})
        self.client_admin = Client()
        self.client_admin.force_login(self.admin)
        patcher = mock.patch("crm.auth_tokens.requests.post", return_value=answer(200, {"ok": True}))
        self.post = patcher.start()
        self.addCleanup(patcher.stop)
        self.url = reverse("staff_credentials", args=[self.target.pk])

    def save_identity(self, **fields):
        data = {"action": "save_identity", "username": fields.pop("username", self.target.username),
                "email": fields.pop("email", self.target.email), **fields}
        return self.client_admin.post(self.url, data, follow=True)

    def chip(self):
        return CHIP.search(self.client_admin.get(self.url).content.decode()).group(1).strip()

    def profile(self):
        return StaffProfile.objects.get(user=self.target)

    def calls(self):
        return [(json.loads(c.kwargs["data"].decode())["event"], c.args[0], c.kwargs["headers"]) for c in self.post.call_args_list]


class CheckboxVerificationPersists(Base):
    def test_ticking_the_box_persists_for_an_unchanged_address(self):
        r = self.save_identity(mark_verified="on")
        self.assertContains(r, "Account details updated.")
        self.assertContains(r, "E-mail marked as verified.")
        p = self.profile()
        self.assertTrue(p.email_verified)
        self.assertIsNotNone(p.email_verified_at)

    def test_chip_shows_the_staff_members_state_not_the_signed_in_admins(self):
        # the admin viewing the page is UNVERIFIED; the staff member is verified -> the chip must say verified
        StaffProfile.objects.filter(user=self.target).update(email_verified=True)
        self.assertFalse(StaffProfile.objects.get(user=self.admin).email_verified)
        self.assertEqual(self.chip(), "E-mail verified")

    def test_chip_says_not_verified_when_only_the_admin_is_verified(self):
        StaffProfile.objects.filter(user=self.admin).update(email_verified=True)
        self.assertFalse(self.profile().email_verified)
        self.assertEqual(self.chip(), "E-mail not verified")

    def test_end_to_end_tick_save_then_page_shows_verified(self):
        self.assertEqual(self.chip(), "E-mail not verified")
        self.save_identity(mark_verified="on")
        self.assertEqual(self.chip(), "E-mail verified")

    def test_saving_without_the_tick_never_verifies(self):
        self.save_identity()
        self.assertFalse(self.profile().email_verified)
        self.assertEqual(self.chip(), "E-mail not verified")

    def test_an_already_verified_address_stays_verified_when_saved_unticked(self):
        StaffProfile.objects.filter(user=self.target).update(email_verified=True)
        self.save_identity()
        self.assertTrue(self.profile().email_verified)

    def test_a_changed_address_must_be_confirmed_again(self):
        StaffProfile.objects.filter(user=self.target).update(email_verified=True)
        self.save_identity(email="new.address@example.com")
        self.assertFalse(self.profile().email_verified)
        self.save_identity(email="new.address@example.com", mark_verified="on")
        self.assertTrue(self.profile().email_verified)

    def test_role_text_on_the_page_is_the_staff_members_not_the_admins(self):
        html = self.client_admin.get(self.url).content.decode()
        self.assertIn("rahul \u00b7 Staff", html)           # the target is Staff; the signed-in admin is Admin and must not leak in
        self.assertNotIn("rahul \u00b7 Admin", html)

    def test_no_view_passes_a_context_variable_named_profile(self):
        """base.html rebinds `profile` to the signed-in user; a view must never rely on a context variable of that name."""
        offenders = []
        for path in pathlib.Path(settings.BASE_DIR, "crm").glob("views*.py"):
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"""["']profile["']\s*:""", line):
                    offenders.append(f"{path.name}:{n}")
        self.assertEqual(offenders, [])


class ResetNeverVerifiesAndLogsWhy(Base):
    def reset(self, email="rahul@example.com"):
        return Client().post(reverse("password_reset"), {"email": email})

    def test_requesting_a_reset_never_verifies_an_address(self):
        for _ in range(3):
            self.reset()
        self.assertFalse(self.profile().email_verified)

    def test_unverified_address_is_ignored_with_no_token_no_request_and_a_logged_reason(self):
        with self.assertLogs("crm.auth_email", level="INFO") as logs:
            r = self.reset()
        self.assertEqual(r.status_code, 302)                                    # same page for everybody: no account enumeration
        self.assertFalse(AuthToken.objects.exists())
        self.post.assert_not_called()
        joined = "\n".join(logs.output)
        self.assertIn("reason=not_verified", joined)
        self.assertNotIn("rahul@example.com", joined)                          # no personal data in the log

    def test_unknown_address_looks_identical_to_the_visitor(self):
        r = self.reset("nobody@example.com")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.url, reverse("password_reset_done"))
        self.post.assert_not_called()

    def test_verified_address_dispatches_to_the_password_reset_webhook(self):
        StaffProfile.objects.filter(user=self.target).update(email_verified=True)
        self.reset()
        self.assertEqual(AuthToken.objects.count(), 1)
        self.assertEqual([(e, u) for e, u, _ in self.calls()], [("password_reset", URL)])
        token = AuthToken.objects.get()
        self.assertEqual(token.delivery_status, AuthToken.DELIVERY_SENT)
        self.assertEqual(token.last_error, "")

    def test_reset_token_is_single_use_and_consumption_does_not_change_other_state(self):
        StaffProfile.objects.filter(user=self.target).update(email_verified=True)
        self.reset()
        token = AuthToken.objects.get()
        self.assertTrue(auth_tokens.consume(token))
        self.assertFalse(auth_tokens.consume(token))

    def test_admin_reset_for_an_unverified_address_is_refused_not_sent(self):
        r = self.client_admin.post(self.url, {"action": "send_reset"}, follow=True)
        self.assertContains(r, "Verify this e-mail address first")
        self.post.assert_not_called()


class WebhookAuthentication(Base):
    def test_request_carries_the_header_key_and_a_valid_signature(self):
        StaffProfile.objects.filter(user=self.target).update(email_verified=True)
        Client().post(reverse("password_reset"), {"email": "rahul@example.com"})
        event, url, headers = self.calls()[0]
        self.assertEqual(headers["X-Growwex-Key"], "hdr-key-abc")
        body = json.loads(self.post.call_args.kwargs["data"].decode())
        canonical = auth_tokens.canonical_string(event, {k: v for k, v in body.items() if k != "event"})
        self.assertTrue(st.verify_signature("sig-secret-xyz", headers["X-Growwex-Timestamp"], canonical, headers["X-Growwex-Signature"]))
        self.assertFalse(st.verify_signature("another-secret", headers["X-Growwex-Timestamp"], canonical, headers["X-Growwex-Signature"]))

    def test_the_three_variable_names_are_distinct_and_used_for_distinct_things(self):
        body, headers = auth_tokens.build_signed_request("password_reset", {"to_email": "a@b.co", "link": "https://crm.example.com/x", "request_id": "r"})
        self.assertEqual(headers["X-Growwex-Key"], settings.N8N_WEBHOOK_KEY)            # header-auth value (n8n credential)
        self.assertNotIn(settings.N8N_WEBHOOK_SECRET, json.dumps(headers))             # the HMAC secret is never sent, only the signature
        self.assertNotIn(SECRET_PATH, json.dumps(headers))                              # the URL's token is not a header

    @override_settings(N8N_WEBHOOK_KEY="", N8N_WEBHOOK_SECRET="")
    def test_missing_key_and_secret_are_reported_in_words(self):
        problems = auth_tokens.delivery_setup_summary()["problems"]
        text = " ".join(problems)
        self.assertIn("N8N_WEBHOOK_KEY", text)
        self.assertIn("N8N_WEBHOOK_SECRET", text)
        self.assertNotIn("hdr-key-abc", text)

    @override_settings(N8N_WEBHOOK_KEY="")
    def test_a_missing_key_header_is_warned_about_once(self):
        auth_tokens._warned.clear()
        StaffProfile.objects.filter(user=self.target).update(email_verified=True)
        with self.assertLogs("crm.auth_email", level="WARNING") as logs:
            Client().post(reverse("password_reset"), {"email": "rahul@example.com"})
        self.assertTrue(any("N8N_WEBHOOK_KEY is empty" in line for line in logs.output))

    def test_verification_uses_the_same_url_when_only_the_password_reset_card_is_configured(self):
        WebhookConfig.objects.filter(key="password_reset_email").update(url="https://n8n.example.com/webhook/from-reset-card-aaaaaaaa")
        WebhookConfig.objects.filter(key="staff_welcome_email").update(url="")
        with override_settings(N8N_AUTH_EMAIL_WEBHOOK_URL=""):
            ok, _ = self.send_verification()
        self.assertTrue(ok)
        self.assertEqual(self.calls()[0][1], "https://n8n.example.com/webhook/from-reset-card-aaaaaaaa")
        self.assertEqual(webhooks.resolve("staff_welcome_email").source, "shared")

    def test_a_staff_welcome_url_of_its_own_wins_and_a_disabled_card_is_never_called(self):
        WebhookConfig.objects.filter(key="staff_welcome_email").update(url="https://n8n.example.com/webhook/welcome-own-bbbbbbbb")
        ok, _ = self.send_verification()
        self.assertEqual(self.calls()[0][1], "https://n8n.example.com/webhook/welcome-own-bbbbbbbb")
        self.post.reset_mock()
        WebhookConfig.objects.filter(key="staff_welcome_email").update(is_enabled=False)
        ok, message = self.send_verification()
        self.assertFalse(ok)
        self.assertIn("disabled", message)
        self.post.assert_not_called()

    def send_verification(self):
        return auth_tokens.send_verification(self.target, self.admin, mock.Mock(build_absolute_uri=lambda p="/": "https://crm.example.com/", META={"REMOTE_ADDR": "1.2.3.4"}))


class FailureReporting(Base):
    def verify_and_get_token(self):
        auth_tokens.send_verification(self.target, self.admin, mock.Mock(build_absolute_uri=lambda p="/": "https://crm.example.com/", META={"REMOTE_ADDR": "1.2.3.4"}))
        return AuthToken.objects.latest("pk")

    def test_workflow_answer_bad_signature_is_captured_with_the_fix(self):
        self.post.return_value = answer(400, {"ok": False, "error": "bad signature"})
        token = self.verify_and_get_token()
        self.assertEqual(token.delivery_status, AuthToken.DELIVERY_FAILED)
        self.assertIn("bad signature", token.last_error)
        self.assertIn("N8N_WEBHOOK_SECRET", token.last_error)

    def test_workflow_not_configured_and_link_not_allowed_have_specific_advice(self):
        self.post.return_value = answer(400, {"ok": False, "error": "workflow not configured"})
        self.assertIn("ALLOWED_LINK_PREFIX", self.verify_and_get_token().last_error)
        self.post.return_value = answer(400, {"ok": False, "error": "link not allowed"})
        self.assertIn("PUBLIC_BASE_URL", self.verify_and_get_token().last_error)

    def test_header_auth_rejection_points_at_the_key_and_explains_the_missing_execution(self):
        self.post.return_value = answer(403, None)
        reason = self.verify_and_get_token().last_error
        self.assertIn("N8N_WEBHOOK_KEY", reason)
        self.assertIn("no execution", reason)

    def test_404_points_at_the_production_url(self):
        self.post.return_value = answer(404, None)
        self.assertIn("PRODUCTION URL", self.verify_and_get_token().last_error)

    def test_timeout_and_connection_errors_never_leak_the_url_or_token(self):
        for exc in (requests.exceptions.Timeout(f"timed out {URL}"), requests.exceptions.ConnectionError(f"url: /webhook/growwex-auth-email-{SECRET_PATH}")):
            self.post.side_effect = exc
            reason = self.verify_and_get_token().last_error
            self.assertNotIn(SECRET_PATH, reason)
            self.assertNotIn("https://", reason)
            self.assertTrue(reason)

    def test_a_hostile_error_body_cannot_inject_markup_or_urls(self):
        self.post.return_value = answer(400, {"ok": False, "error": "<script>alert(1)</script> see https://evil.example/x?k=" + "A" * 200})
        reason = self.verify_and_get_token().last_error
        self.assertNotIn("<", reason)
        self.assertNotIn("://", reason)
        self.assertLessEqual(len(reason), 300)

    def test_the_credentials_page_shows_the_reason_but_no_secret(self):
        self.post.return_value = answer(400, {"ok": False, "error": "bad signature"})
        self.verify_and_get_token()
        html = self.client_admin.get(self.url).content.decode()
        self.assertIn("bad signature", html)
        for secret in (SECRET_PATH, "hdr-key-abc", "sig-secret-xyz"):
            self.assertNotIn(secret, html)

    def test_admin_action_message_names_the_reason(self):
        self.post.return_value = answer(400, {"ok": False, "error": "bad signature"})
        r = self.client_admin.post(self.url, {"action": "send_verification"}, follow=True)
        self.assertContains(r, "could not be handed")
        self.assertContains(r, "bad signature")

    def test_failure_is_recorded_on_the_webhook_card_without_the_url(self):
        self.post.return_value = answer(400, {"ok": False, "error": "bad signature"})
        self.verify_and_get_token()
        row = WebhookConfig.objects.get(key="staff_welcome_email")
        self.assertEqual(row.last_status, "failed")
        self.assertNotIn(SECRET_PATH, row.last_error)

    def test_every_attempt_writes_one_safe_log_line(self):
        self.post.return_value = answer(400, {"ok": False, "error": "bad signature"})
        with self.assertLogs("crm.auth_email", level="INFO") as logs:
            self.verify_and_get_token()
        line = next(l for l in logs.output if "result=FAILED" in l)
        self.assertIn("event=verify_email", line)
        self.assertIn("host=n8n.example.com", line)
        for private in (SECRET_PATH, "rahul@example.com", "hdr-key-abc", "sig-secret-xyz"):
            self.assertNotIn(private, "\n".join(logs.output))


class DiagnosisCommand(Base):
    def run_cmd(self, *args):
        out = io.StringIO()
        try:
            call_command("diagnose_auth_email", *args, stdout=out)
            code = 0
        except SystemExit as exc:
            code = exc.code
        return out.getvalue(), code

    def test_output_has_names_and_yes_no_but_never_a_secret(self):
        text, code = self.run_cmd()
        self.assertIn("N8N_WEBHOOK_KEY", text)
        self.assertIn("host=n8n.example.com", text)
        for private in (SECRET_PATH, "hdr-key-abc", "sig-secret-xyz", "rahul@example.com"):
            self.assertNotIn(private, text)

    @override_settings(N8N_WEBHOOK_KEY="", PUBLIC_BASE_URL="")
    def test_exit_code_is_nonzero_when_something_is_missing(self):
        text, code = self.run_cmd()
        self.assertEqual(code, 1)
        self.assertIn("N8N_WEBHOOK_KEY", text)

    def test_probe_sends_the_test_event_not_an_email(self):
        text, _ = self.run_cmd("--probe")
        events = [e for e, _, _ in self.calls()]
        self.assertTrue(events)
        self.assertEqual(set(events), {"webhook_test"})
