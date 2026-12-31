"""
Run:  python manage.py test crm.tests_password_reset --settings=kota_money.settings_test

Forgot password through n8n with secure tokens, and e-mail verification. Nothing talks to the network:
crm.auth_tokens.requests.post is mocked and every call it receives is inspected (headers, signature, payload).
"""
import json
from datetime import timedelta
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import auth_tokens, security_tokens as st
from .models import AuthRequestLog, AuthToken, AuditLog, StaffProfile

User = get_user_model()


def make_user(username="rahul", email="rahul@kota.test", verified=True, status=StaffProfile.STATUS_ACTIVE, **kw):
    user = User.objects.create_user(username, email=email, password="Old-Passw0rd!x", first_name="Rahul", **kw)
    profile, _ = StaffProfile.objects.get_or_create(user=user)
    profile.status, profile.email_verified = status, verified
    profile.save()
    return user


def ok_response():
    return mock.Mock(status_code=200)


class Base(TestCase):
    def setUp(self):
        self.user = make_user()
        self.post = mock.patch("crm.auth_tokens.requests.post", return_value=ok_response())
        self.mock_post = self.post.start()
        self.addCleanup(self.post.stop)

    def sent(self):
        """[(event, payload, headers)] for every webhook call so far."""
        out = []
        for call in self.mock_post.call_args_list:
            body = json.loads(call.kwargs["data"].decode("utf-8"))
            out.append((body["event"], body, call.kwargs["headers"]))
        return out

    def request_reset(self, email="rahul@kota.test", client=None):
        return (client or Client()).post(reverse("password_reset"), {"email": email})

    def raw_token_from_last_call(self):
        link = self.sent()[-1][1]["link"]
        return link.rstrip("/").rsplit("/", 1)[1]


class RequestReset(Base):
    def test_known_verified_email_creates_token_and_calls_n8n_once(self):
        r = self.request_reset()
        self.assertRedirects(r, reverse("password_reset_done"))
        self.assertEqual(AuthToken.objects.filter(user=self.user, purpose="password_reset").count(), 1)
        events = self.sent()
        self.assertEqual(len(events), 1)
        event, payload, headers = events[0]
        self.assertEqual(event, "password_reset")
        self.assertEqual(payload["to_email"], "rahul@kota.test")
        self.assertTrue(payload["link"].startswith("https://crm.test/password-reset/confirm/"))
        self.assertEqual(headers["X-Growwex-Key"], "test-key")

    def test_signature_verifies_and_covers_recipient_and_link(self):
        self.request_reset()
        event, payload, headers = self.sent()[0]
        canon = auth_tokens.canonical_string(event, payload)
        self.assertTrue(st.verify_signature("test-signing-secret", headers["X-Growwex-Timestamp"], canon, headers["X-Growwex-Signature"]))
        tampered = auth_tokens.canonical_string(event, {**payload, "to_email": "evil@x.com"})
        self.assertFalse(st.verify_signature("test-signing-secret", headers["X-Growwex-Timestamp"], tampered, headers["X-Growwex-Signature"]))

    def test_raw_token_is_never_stored(self):
        self.request_reset()
        raw = self.raw_token_from_last_call()
        token = AuthToken.objects.get()
        self.assertNotEqual(token.token_hash, raw)
        self.assertNotIn(raw, token.token_hash)
        self.assertEqual(token.token_hash, st.hash_token(raw, auth_tokens._pepper()))
        self.assertGreaterEqual(len(raw), 43)

    def test_response_is_identical_for_unknown_unverified_inactive_and_valid(self):
        make_user("noverify", "nv@kota.test", verified=False)
        make_user("gone", "gone@kota.test", status=StaffProfile.STATUS_INACTIVE)
        make_user("off", "off@kota.test", is_active=False)
        results = []
        for email in ("rahul@kota.test", "nobody@kota.test", "nv@kota.test", "gone@kota.test", "off@kota.test"):
            r = self.request_reset(email)
            results.append((r.status_code, r["Location"]))
        self.assertEqual(len(set(results)), 1)
        self.assertEqual(len(self.sent()), 1)                    # only the valid one was mailed
        self.assertEqual(AuthToken.objects.count(), 1)

    @override_settings(PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL=False)
    def test_verification_requirement_can_be_lifted(self):
        make_user("noverify", "nv@kota.test", verified=False)
        self.request_reset("nv@kota.test")
        self.assertEqual(len(self.sent()), 1)

    def test_email_case_insensitive_and_ambiguous_email_never_guessed(self):
        self.request_reset("RAHUL@Kota.Test")
        self.assertEqual(len(self.sent()), 1)
        make_user("twin", "same@kota.test"); make_user("twin2", "SAME@kota.test")
        self.request_reset("same@kota.test")
        self.assertEqual(len(self.sent()), 1)

    def test_new_request_voids_the_previous_link(self):
        self.request_reset()
        first = self.raw_token_from_last_call()
        self.request_reset()
        second = self.raw_token_from_last_call()
        self.assertIsNone(auth_tokens.lookup(first, AuthToken.PURPOSE_PASSWORD_RESET))
        self.assertIsNotNone(auth_tokens.lookup(second, AuthToken.PURPOSE_PASSWORD_RESET))

    def test_rate_limit_per_email_then_silently_stops_sending(self):
        for _ in range(3):
            self.request_reset()
        self.assertEqual(len(self.sent()), 3)
        r = self.request_reset()
        self.assertRedirects(r, reverse("password_reset_done"))      # same answer, no hint
        self.assertEqual(len(self.sent()), 3)

    @override_settings(PASSWORD_RESET_MAX_PER_IP_PER_HOUR=2)
    def test_rate_limit_per_ip_applies_to_unknown_addresses_too(self):
        for i in range(2):
            self.request_reset(f"nobody{i}@x.test")
        self.request_reset("rahul@kota.test")                         # same IP: now over the limit
        self.assertEqual(len(self.sent()), 0)

    def test_old_request_log_rows_are_pruned_and_hold_no_plain_email(self):
        AuthRequestLog.objects.create(subject_hash="x" * 64, ip="1.1.1.1")
        AuthRequestLog.objects.update(created_at=timezone.now() - timedelta(days=3))
        self.request_reset("nobody@x.test")
        self.assertEqual(AuthRequestLog.objects.count(), 1)
        self.assertNotIn("nobody", AuthRequestLog.objects.get().subject_hash)

    def test_n8n_failure_is_recorded_but_user_sees_the_same_page(self):
        self.mock_post.side_effect = requests.exceptions.ConnectionError("down")
        with mock.patch("crm.auth_tokens.time.sleep"):
            r = self.request_reset()
        self.assertRedirects(r, reverse("password_reset_done"))
        token = AuthToken.objects.get()
        self.assertEqual(token.delivery_status, AuthToken.DELIVERY_FAILED)
        self.assertEqual(self.mock_post.call_count, auth_tokens.DISPATCH_ATTEMPTS)

    def test_4xx_from_n8n_is_not_retried(self):
        self.mock_post.return_value = mock.Mock(status_code=401)
        self.request_reset()
        self.assertEqual(self.mock_post.call_count, 1)
        self.assertTrue(AuthToken.objects.get().last_error.startswith("HTTP 401"))   # now followed by what to check (N8N_WEBHOOK_KEY)

    def test_5xx_is_retried_once_then_recorded(self):
        self.mock_post.return_value = mock.Mock(status_code=502)
        with mock.patch("crm.auth_tokens.time.sleep"):
            self.request_reset()
        self.assertEqual(self.mock_post.call_count, auth_tokens.DISPATCH_ATTEMPTS)

    def test_retry_command_reissues_a_new_link_for_failed_delivery(self):
        self.mock_post.return_value = mock.Mock(status_code=502)
        with mock.patch("crm.auth_tokens.time.sleep"):
            self.request_reset()
        self.mock_post.reset_mock(); self.mock_post.return_value = ok_response()
        self.assertEqual(auth_tokens.retry_failed(), 1)
        self.assertEqual(AuthToken.objects.filter(delivery_status="sent").count(), 1)
        self.assertEqual(auth_tokens.retry_failed(), 0)               # nothing left to retry


class ConfirmReset(Base):
    NEW = "Brand-New-Passw0rd!"

    def setUp(self):
        super().setUp()
        self.request_reset()
        self.raw = self.raw_token_from_last_call()
        self.url = reverse("password_reset_confirm", args=[self.raw])

    def test_get_shows_form_and_sets_privacy_headers_without_consuming(self):
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["validlink"])
        self.assertEqual(r["Referrer-Policy"], "no-referrer")
        self.assertIn("no-store", r["Cache-Control"])
        self.assertIsNone(AuthToken.objects.get().used_at)              # a mail scanner opening the link changes nothing

    def test_valid_reset_changes_password_marks_used_and_logs_in_works(self):
        r = self.client.post(self.url, {"new_password1": self.NEW, "new_password2": self.NEW})
        self.assertRedirects(r, reverse("password_reset_complete"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.NEW))
        self.assertIsNotNone(AuthToken.objects.get().used_at)
        self.assertTrue(Client().login(username="rahul", password=self.NEW))
        self.assertTrue(AuditLog.objects.filter(action="password_reset_completed").exists())
        self.assertEqual(self.sent()[-1][0], "password_changed")         # security notice mail

    def test_token_is_single_use(self):
        self.client.post(self.url, {"new_password1": self.NEW, "new_password2": self.NEW})
        r = Client().post(self.url, {"new_password1": "Another-Passw0rd!", "new_password2": "Another-Passw0rd!"})
        self.assertFalse(r.context["validlink"])
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.NEW))

    def test_expired_token_rejected(self):
        AuthToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertFalse(self.client.get(self.url).context["validlink"])
        r = self.client.post(self.url, {"new_password1": self.NEW, "new_password2": self.NEW})
        self.assertFalse(r.context["validlink"])
        self.user.refresh_from_db()
        self.assertFalse(self.user.check_password(self.NEW))

    def test_wrong_short_and_junk_tokens_rejected(self):
        for bad in ("x" * 43, "short", "a" * 200, self.raw[:-1] + ("A" if self.raw[-1] != "A" else "B")):
            r = self.client.get(reverse("password_reset_confirm", args=[bad]))
            self.assertFalse(r.context["validlink"], bad)

    def test_token_of_a_deactivated_account_rejected(self):
        User.objects.filter(pk=self.user.pk).update(is_active=False)
        self.assertFalse(self.client.get(self.url).context["validlink"])

    def test_a_verification_token_cannot_be_used_as_a_reset_token(self):
        token, raw = auth_tokens.issue_token(self.user, AuthToken.PURPOSE_VERIFY_EMAIL, self.user.email)
        self.assertFalse(self.client.get(reverse("password_reset_confirm", args=[raw])).context["validlink"])

    def test_password_rules_enforced_and_mismatch_rejected(self):
        r = self.client.post(self.url, {"new_password1": "12345678", "new_password2": "12345678"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["form"].errors)
        r = self.client.post(self.url, {"new_password1": self.NEW, "new_password2": self.NEW + "x"})
        self.assertIn("new_password2", r.context["form"].errors)
        self.assertIsNone(AuthToken.objects.get().used_at)              # failed attempts do not burn the link

    def test_existing_sessions_are_signed_out_after_reset(self):
        c = Client(); c.login(username="rahul", password="Old-Passw0rd!x")
        self.client.post(self.url, {"new_password1": self.NEW, "new_password2": self.NEW})
        self.assertEqual(c.get(reverse("dashboard")).status_code, 302)

    def test_reset_also_verifies_the_email_that_received_it(self):
        StaffProfile.objects.filter(user=self.user).update(email_verified=False)
        self.client.post(self.url, {"new_password1": self.NEW, "new_password2": self.NEW})
        self.assertTrue(StaffProfile.objects.get(user=self.user).email_verified)


class EmailVerification(Base):
    def setUp(self):
        super().setUp()
        StaffProfile.objects.filter(user=self.user).update(email_verified=False, email_verified_at=None)
        self.token, self.raw = auth_tokens.issue_token(self.user, AuthToken.PURPOSE_VERIFY_EMAIL, self.user.email)
        self.url = reverse("email_verify", args=[self.raw])

    def test_get_only_asks_for_confirmation(self):
        r = self.client.get(self.url)
        self.assertEqual(r.context["state"], "confirm")
        self.assertFalse(StaffProfile.objects.get(user=self.user).email_verified)

    def test_post_verifies_once(self):
        r = self.client.post(self.url)
        self.assertEqual(r.context["state"], "done")
        profile = StaffProfile.objects.get(user=self.user)
        self.assertTrue(profile.email_verified)
        self.assertIsNotNone(profile.email_verified_at)
        self.assertEqual(self.client.get(self.url).context["state"], "invalid")

    def test_link_dies_if_the_address_changed(self):
        User.objects.filter(pk=self.user.pk).update(email="other@kota.test")
        self.assertEqual(self.client.post(self.url).context["state"], "invalid")
        self.assertFalse(StaffProfile.objects.get(user=self.user).email_verified)

    def test_expired(self):
        AuthToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get(self.url).context["state"], "invalid")


class PagesStillWork(TestCase):
    def test_public_pages_render_without_login(self):
        for name in ("password_reset", "password_reset_done", "password_reset_complete"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)

    def test_login_page_links_to_forgot_password(self):
        self.assertContains(self.client.get(reverse("login")), reverse("password_reset"))
