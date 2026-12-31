"""
Run:  python manage.py test crm.tests_webhook_integrations --settings=kota_money.settings_test

Settings > Integrations > n8n Automation: several independent webhooks, admin-only management, the safe Test Connection
event, dedicated Password Reset webhook, Lead Sync backward compatibility and the data migration.
Nothing talks to the network: requests.post is mocked and every call it receives is inspected.
"""
import importlib
import json
from unittest import mock

import requests
from django.apps import apps as django_apps
from django.core.management import call_command
from django.test import Client, override_settings
from django.urls import reverse

from . import auth_tokens, lead_sync, n8n_integration, webhook_urls, webhooks
from .models import AuditLog, Lead, Setting, WebhookConfig
from .settings_store import get_n8n_webhook_url, set_setting
from .tests_navigation import NavBase

SECRET = "s3cr3t-token-abc123def456"
URL_A = f"https://n8n.example.com/webhook/a-{SECRET}"
URL_B = f"https://n8n.example.com/webhook/b-{SECRET}"
LEAD_URL = f"https://n8n.example.com/webhook/lead-{SECRET}"
AUTH_URL = f"https://n8n.example.com/webhook/auth-{SECRET}"


def ok_response(status=200):
    response = mock.Mock(status_code=status)
    response.raise_for_status = mock.Mock()
    return response


def error_response(status=500):
    response = mock.Mock(status_code=status)
    exc = requests.exceptions.HTTPError(f"{status} Server Error for url: {LEAD_URL}")
    exc.response = response
    response.raise_for_status = mock.Mock(side_effect=exc)
    return response


class Base(NavBase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch("crm.webhooks._resolves_to_private_network", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def row(self, key):
        return WebhookConfig.objects.get(key=key)

    def save(self, key, client=None, **fields):
        data = {"name": fields.pop("name", self.row(key).name), "description": fields.pop("description", ""), **fields}
        return (client or self.admin_c).post(reverse("webhook_save", args=[key]), data)

    def run_test_button(self, key, client=None):
        return (client or self.admin_c).post(reverse("webhook_test", args=[key]), HTTP_X_REQUESTED_WITH="XMLHttpRequest")


class SeededWorkflows(Base):
    def test_the_ten_standard_workflows_exist(self):
        keys = set(WebhookConfig.objects.values_list("key", flat=True))
        self.assertTrue({
            "lead_sync", "password_reset_email", "staff_welcome_email", "followup_reminders", "whatsapp_automation",
            "contact_sync", "bulk_whatsapp_campaigns", "custom_workflow_1", "custom_workflow_2", "custom_workflow_3",
        } <= keys)

    def test_seeding_does_not_copy_environment_variables_into_the_database(self):
        self.assertEqual(self.row("lead_sync").url, "")
        self.assertEqual(self.row("password_reset_email").url, "")


class CreateAndUpdate(Base):
    def test_create_two_independent_workflows(self):
        self.admin_c.post(reverse("webhook_create"), {"name": "Loan Alert", "url": URL_A, "description": "a", "enabled": "on"})
        self.admin_c.post(reverse("webhook_create"), {"name": "Payment Alert", "url": URL_B, "enabled": "on"})
        a, b = self.row("loan_alert"), self.row("payment_alert")
        self.assertEqual((a.url, b.url), (URL_A, URL_B))
        self.assertFalse(a.is_system)
        self.save("loan_alert", url="https://n8n.example.com/webhook/changed-" + SECRET, enabled="on")
        self.assertEqual(self.row("payment_alert").url, URL_B)          # untouched

    def test_duplicate_key_is_rejected(self):
        self.admin_c.post(reverse("webhook_create"), {"name": "Loan Alert", "url": URL_A})
        before = WebhookConfig.objects.count()
        resp = self.admin_c.post(reverse("webhook_create"), {"name": "Another", "key": "loan_alert", "url": URL_B}, follow=True)
        self.assertEqual(WebhookConfig.objects.count(), before)
        self.assertEqual(self.row("loan_alert").url, URL_A)
        self.assertContains(resp, "already exists")

    def test_duplicate_of_a_system_key_is_rejected(self):
        before = WebhookConfig.objects.count()
        self.admin_c.post(reverse("webhook_create"), {"name": "Lead Sync copy", "key": "lead_sync", "url": URL_B})
        self.assertEqual(WebhookConfig.objects.count(), before)

    def test_invalid_key_is_rejected(self):
        before = WebhookConfig.objects.count()
        self.admin_c.post(reverse("webhook_create"), {"name": "x", "key": "Bad Key!", "url": URL_A})
        self.assertEqual(WebhookConfig.objects.count(), before)

    def test_update_url_name_and_description(self):
        self.save("custom_workflow_1", name="Renamed", description="New text", url=URL_A, enabled="on")
        row = self.row("custom_workflow_1")
        self.assertEqual((row.name, row.description, row.url), ("Renamed", "New text", URL_A))
        self.assertEqual(row.updated_by, self.admin)

    def test_blank_url_keeps_the_stored_url_and_clear_removes_it(self):
        self.save("custom_workflow_1", url=URL_A, enabled="on")
        self.save("custom_workflow_1", url="", enabled="on")
        self.assertEqual(self.row("custom_workflow_1").url, URL_A)
        self.save("custom_workflow_1", url="", clear_url="on", enabled="on")
        self.assertEqual(self.row("custom_workflow_1").url, "")

    def test_changing_the_url_resets_the_old_connection_status(self):
        WebhookConfig.objects.filter(key="custom_workflow_1").update(url=URL_A, last_status="success", last_http_status=200)
        self.save("custom_workflow_1", url=URL_B, enabled="on")
        row = self.row("custom_workflow_1")
        self.assertEqual((row.last_status, row.last_http_status), ("unknown", None))

    def test_delete_custom_workflow_but_never_a_system_one(self):
        self.admin_c.post(reverse("webhook_delete", args=["custom_workflow_2"]))
        self.assertFalse(WebhookConfig.objects.filter(key="custom_workflow_2").exists())
        self.admin_c.post(reverse("webhook_delete", args=["password_reset_email"]))
        self.assertTrue(WebhookConfig.objects.filter(key="password_reset_email").exists())

    def test_unknown_key_is_404(self):
        self.assertEqual(self.admin_c.post(reverse("webhook_save", args=["nope"]), {"name": "x"}).status_code, 404)


class UrlValidation(Base):
    def assert_rejected(self, url):
        self.save("custom_workflow_1", url=url, enabled="on")
        self.assertEqual(self.row("custom_workflow_1").url, "", url)

    def test_unsafe_or_malformed_urls_are_rejected_on_save(self):
        for url in ["http://n8n.example.com/webhook/x", "ftp://n8n.example.com/x", "not a url", "https://localhost/x",
                    "https://127.0.0.1/x", "https://10.1.2.3/x", "https://192.168.0.5/x", "https://169.254.169.254/latest",
                    "https://[::1]/x", "https://user:pw@n8n.example.com/x", "https://service.internal/x", "https://" + "a" * 600]:
            with self.subTest(url=url[:60]):
                self.assert_rejected(url)

    def test_invalid_url_on_create_adds_nothing(self):
        before = WebhookConfig.objects.count()
        self.admin_c.post(reverse("webhook_create"), {"name": "Bad", "url": "https://10.0.0.1/hook"})
        self.assertEqual(WebhookConfig.objects.count(), before)

    def test_error_message_never_echoes_the_submitted_url(self):
        resp = self.admin_c.post(reverse("webhook_save", args=["custom_workflow_1"]),
                                 {"name": "x", "url": f"http://n8n.example.com/webhook/{SECRET}"}, follow=True)
        self.assertNotContains(resp, SECRET)

    def test_helper_accepts_a_normal_production_url(self):
        self.assertEqual(webhook_urls.validate_url(URL_A), "")
        self.assertEqual(webhook_urls.validate_url(""), "")

    def test_http_is_allowed_only_in_debug(self):
        self.assertNotEqual(webhook_urls.validate_url("http://n8n.example.com/x", allow_http=False), "")
        self.assertEqual(webhook_urls.validate_url("http://n8n.example.com/x", allow_http=True), "")


class EnableDisable(Base):
    def test_toggle_off_and_on(self):
        self.save("custom_workflow_1", url=URL_A)                      # no "enabled" -> disabled
        self.assertFalse(self.row("custom_workflow_1").is_enabled)
        self.save("custom_workflow_1", enabled="on")
        self.assertTrue(self.row("custom_workflow_1").is_enabled)

    def test_disabled_workflow_receives_no_request(self):
        WebhookConfig.objects.filter(key="custom_workflow_1").update(url=URL_A, is_enabled=False)
        with mock.patch("requests.post") as post:
            with self.assertRaises(webhooks.WebhookDisabled):
                webhooks.send("custom_workflow_1", "ping", {})
            result = webhooks.test_connection("custom_workflow_1")
        post.assert_not_called()
        self.assertFalse(result.ok)
        self.assertIn("disabled", result.message.lower())

    def test_missing_configuration_is_a_clear_error_not_silent_success(self):
        with mock.patch("requests.post") as post:
            with self.assertRaises(webhooks.WebhookNotConfigured) as ctx:
                webhooks.send("custom_workflow_3", "ping", {})
        post.assert_not_called()
        self.assertIn("not configured", str(ctx.exception))

    def test_generic_send_delivers_to_that_workflow_only(self):
        WebhookConfig.objects.filter(key="custom_workflow_1").update(url=URL_A)
        WebhookConfig.objects.filter(key="custom_workflow_2").update(url=URL_B)
        with mock.patch("requests.post", return_value=ok_response()) as post:
            status = webhooks.send("custom_workflow_2", "ping", {"x": 1})
        self.assertEqual(status, 200)
        self.assertEqual(post.call_args.args[0], URL_B)
        self.assertEqual(post.call_args.kwargs["json"], {"event": "ping", "workflow_key": "custom_workflow_2", "x": 1})
        self.assertEqual(self.row("custom_workflow_2").last_status, "success")
        self.assertEqual(self.row("custom_workflow_1").last_status, "unknown")


class Permissions(Base):
    def endpoints(self):
        return [("webhook_create", [], {"name": "Hack", "url": URL_A}),
                ("webhook_save", ["custom_workflow_1"], {"name": "Hack", "url": URL_A, "enabled": "on"}),
                ("webhook_test", ["custom_workflow_1"], {}),
                ("webhook_delete", ["custom_workflow_2"], {})]

    def test_staff_cannot_use_any_endpoint(self):
        WebhookConfig.objects.filter(key="custom_workflow_1").update(url=URL_A)
        before = list(WebhookConfig.objects.values_list("key", "url", "is_enabled").order_by("key"))
        with mock.patch("requests.post") as post:
            for name, args, data in self.endpoints():
                self.assertEqual(self.staff_c.post(reverse(name, args=args), data).status_code, 403, name)
        post.assert_not_called()
        self.assertEqual(before, list(WebhookConfig.objects.values_list("key", "url", "is_enabled").order_by("key")))

    def test_anonymous_is_sent_to_login(self):
        for name, args, data in self.endpoints():
            resp = Client().post(reverse(name, args=args), data)
            self.assertEqual(resp.status_code, 302, name)
            self.assertIn("login", resp["Location"])

    def test_endpoints_are_post_only(self):
        for name, args, _ in self.endpoints():
            self.assertEqual(self.admin_c.get(reverse(name, args=args)).status_code, 405, name)

    def test_csrf_is_enforced(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.admin)
        resp = client.post(reverse("webhook_save", args=["custom_workflow_1"]), {"name": "x", "url": URL_A})
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(self.row("custom_workflow_1").url, "")

    def test_staff_do_not_see_the_integrations_section(self):
        WebhookConfig.objects.filter(key="custom_workflow_1").update(url=URL_A)
        resp = self.staff_c.get(reverse("settings_page"), {"section": "integrations"})
        self.assertEqual(resp.context["section"], "account")
        self.assertNotContains(resp, "n8n.example.com")
        self.assertNotContains(resp, "Add New Workflow")

    def test_admin_page_renders_masked_urls_only(self):
        WebhookConfig.objects.filter(key="custom_workflow_1").update(url=URL_A)
        resp = self.admin_c.get(reverse("settings_page"), {"section": "integrations"})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Add New Workflow")
        self.assertContains(resp, "Test Connection")
        self.assertNotContains(resp, SECRET)
        self.assertNotContains(resp, URL_A)

    def test_old_n8n_section_name_still_opens_integrations(self):
        resp = self.admin_c.get(reverse("settings_page"), {"section": "n8n"})
        self.assertEqual(resp.context["section"], "integrations")

    def test_webhook_url_is_not_exposed_to_every_template(self):
        resp = self.admin_c.get(reverse("dashboard"))
        self.assertNotIn("N8N_LEAD_WEBHOOK_URL", resp.context)


class AuditTrail(Base):
    def test_audit_entries_never_contain_the_full_url(self):
        self.save("custom_workflow_1", url=URL_A, enabled="on")
        self.admin_c.post(reverse("webhook_delete", args=["custom_workflow_1"]))
        text = json.dumps([[a.summary, a.details] for a in AuditLog.objects.all()], default=str)
        self.assertIn("custom_workflow_1", text)
        self.assertNotIn(SECRET, text)


class TestConnection(Base):
    def configure(self, key="custom_workflow_1", url=URL_A):
        WebhookConfig.objects.filter(key=key).update(url=url)

    def test_success_sends_only_the_dedicated_test_event(self):
        self.configure()
        with mock.patch("requests.post", return_value=ok_response()) as post:
            data = self.run_test_button("custom_workflow_1").json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["http_status"], 200)
        self.assertEqual(post.call_count, 1)
        body, headers = post.call_args.kwargs["json"], post.call_args.kwargs["headers"]
        self.assertEqual((body["event"], body["test"], body["dry_run"]), ("webhook_test", True, True))
        self.assertEqual(headers["X-Growwex-Test"], "1")
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        for customer_key in ("lead_id", "name", "contact_no", "email", "to_email", "link", "phone"):
            self.assertNotIn(customer_key, body)
        row = self.row("custom_workflow_1")
        self.assertEqual((row.last_status, row.last_http_status), ("success", 200))
        self.assertIsNotNone(row.last_success_at)

    def test_http_failure_is_reported_with_the_status(self):
        self.configure()
        with mock.patch("requests.post", return_value=ok_response(500)):
            data = self.run_test_button("custom_workflow_1").json()
        self.assertFalse(data["ok"])
        self.assertEqual(data["http_status"], 500)
        self.assertEqual(data["status_label"], "Failing")
        row = self.row("custom_workflow_1")
        self.assertEqual(row.last_status, "failed")
        self.assertTrue(row.last_error)

    def test_404_and_auth_errors_have_specific_messages(self):
        self.configure()
        with mock.patch("requests.post", return_value=ok_response(404)):
            self.assertIn("404", self.run_test_button("custom_workflow_1").json()["message"])
        with mock.patch("requests.post", return_value=ok_response(403)):
            self.assertIn("authentication", self.run_test_button("custom_workflow_1").json()["message"])

    def test_timeout_and_connection_errors_never_leak_the_url(self):
        self.configure()
        for exc in (requests.exceptions.Timeout(f"timed out {URL_A}"),
                    requests.exceptions.ConnectionError(f"HTTPSConnectionPool: url: /webhook/a-{SECRET}")):
            with mock.patch("requests.post", side_effect=exc):
                resp = self.run_test_button("custom_workflow_1")
            data = resp.json()
            self.assertFalse(data["ok"])
            self.assertNotIn(SECRET, resp.content.decode())
            self.assertNotIn(SECRET, self.row("custom_workflow_1").last_error)

    def test_unconfigured_workflow_makes_no_request(self):
        with mock.patch("requests.post") as post:
            data = self.run_test_button("custom_workflow_3").json()
        post.assert_not_called()
        self.assertFalse(data["ok"])

    def test_host_resolving_to_a_private_address_is_refused(self):
        self.configure()
        with mock.patch("crm.webhooks._resolves_to_private_network", return_value=True), mock.patch("requests.post") as post:
            data = self.run_test_button("custom_workflow_1").json()
        post.assert_not_called()
        self.assertFalse(data["ok"])

    def test_test_event_does_not_touch_the_circuit_breaker(self):
        self.configure()
        with mock.patch("requests.post", side_effect=requests.exceptions.ConnectionError("x")), \
                mock.patch("crm.webhooks.resilience.record_failure") as failure:
            self.run_test_button("custom_workflow_1")
        failure.assert_not_called()

    def test_non_ajax_button_redirects_with_a_message(self):
        self.configure()
        with mock.patch("requests.post", return_value=ok_response()):
            resp = self.admin_c.post(reverse("webhook_test", args=["custom_workflow_1"]), follow=True)
        self.assertContains(resp, "Connected")

    def test_auth_workflows_are_tested_with_the_signed_headers_and_no_recipient(self):
        WebhookConfig.objects.filter(key="password_reset_email").update(url=AUTH_URL)
        with mock.patch("requests.post", return_value=ok_response()) as post:
            self.assertTrue(self.run_test_button("password_reset_email").json()["ok"])
        body = json.loads(post.call_args.kwargs["data"].decode("utf-8"))
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(body["event"], "webhook_test")
        self.assertNotIn("to_email", body)
        self.assertEqual(headers["X-Growwex-Key"], "test-key")
        self.assertIn("X-Growwex-Signature", headers)
        self.assertEqual(headers["X-Growwex-Test"], "1")


class PasswordResetSeparation(Base):
    PAYLOAD = {"to_email": "rahul@kota.test", "name": "Rahul", "link": "https://crm.test/reset/abc", "expires_minutes": 30,
               "request_id": "auth-1", "initiated_by_admin": False}

    def set_urls(self):
        WebhookConfig.objects.filter(key="lead_sync").update(url=LEAD_URL)
        WebhookConfig.objects.filter(key="password_reset_email").update(url=AUTH_URL)

    def test_password_reset_uses_its_own_webhook_never_lead_sync(self):
        self.set_urls()
        with mock.patch("requests.post", return_value=ok_response()) as post:
            ok, _ = auth_tokens._post_signed("password_reset", self.PAYLOAD)
            auth_tokens._post_signed("password_changed", self.PAYLOAD)
        self.assertTrue(ok)
        self.assertEqual([c.args[0] for c in post.call_args_list], [AUTH_URL, AUTH_URL])

    def test_lead_sync_never_uses_the_password_reset_webhook(self):
        self.set_urls()
        self.assertEqual(webhooks.resolve("lead_sync").url, LEAD_URL)
        self.assertEqual(webhooks.resolve("password_reset_email").url, AUTH_URL)

    @override_settings(N8N_AUTH_EMAIL_WEBHOOK_URL="", N8N_LEAD_WEBHOOK_URL=LEAD_URL)
    def test_unconfigured_password_reset_does_not_fall_back_to_lead_sync(self):
        with mock.patch("requests.post") as post:
            ok, error = auth_tokens._post_signed("password_reset", self.PAYLOAD)
        post.assert_not_called()
        self.assertFalse(ok)
        self.assertIn("not configured", error)
        self.assertEqual(self.row("password_reset_email").last_status, "failed")

    def test_disabled_password_reset_workflow_gets_no_request(self):
        self.set_urls()
        WebhookConfig.objects.filter(key="password_reset_email").update(is_enabled=False)
        with mock.patch("requests.post") as post:
            ok, error = auth_tokens._post_signed("password_reset", self.PAYLOAD)
        post.assert_not_called()
        self.assertFalse(ok)
        self.assertIn("disabled", error)

    def test_environment_variable_still_works_when_no_url_is_saved(self):
        with mock.patch("requests.post", return_value=ok_response()) as post:
            ok, _ = auth_tokens._post_signed("password_reset", self.PAYLOAD)
        self.assertTrue(ok)
        from django.conf import settings
        self.assertEqual(post.call_args.args[0], settings.N8N_AUTH_EMAIL_WEBHOOK_URL)

    def test_verification_email_uses_staff_welcome_then_falls_back_to_the_auth_url(self):
        from django.conf import settings
        with mock.patch("requests.post", return_value=ok_response()) as post:
            auth_tokens._post_signed("verify_email", self.PAYLOAD)
            self.assertEqual(post.call_args.args[0], settings.N8N_AUTH_EMAIL_WEBHOOK_URL)
            WebhookConfig.objects.filter(key="staff_welcome_email").update(url=URL_B)
            auth_tokens._post_signed("verify_email", self.PAYLOAD)
            self.assertEqual(post.call_args.args[0], URL_B)

    def test_signing_is_unchanged(self):
        self.set_urls()
        with mock.patch("requests.post", return_value=ok_response()) as post:
            auth_tokens._post_signed("password_reset", self.PAYLOAD)
        headers = post.call_args.kwargs["headers"]
        self.assertEqual(headers["X-Growwex-Key"], "test-key")
        from . import security_tokens as st
        canon = auth_tokens.canonical_string("password_reset", self.PAYLOAD)
        self.assertTrue(st.verify_signature("test-signing-secret", headers["X-Growwex-Timestamp"], canon, headers["X-Growwex-Signature"]))


class LeadSyncBackwardCompatibility(Base):
    def make_lead(self):
        return Lead.objects.create(customer_name="Compat Lead", contact_number="9000000042")

    def test_environment_url_is_still_used_when_nothing_is_saved(self):
        from django.conf import settings
        self.assertEqual(webhooks.resolve("lead_sync").url, settings.N8N_LEAD_WEBHOOK_URL)
        self.assertEqual(get_n8n_webhook_url(), settings.N8N_LEAD_WEBHOOK_URL)

    def test_resolution_order_saved_then_legacy_then_environment(self):
        set_setting("n8n_webhook_url", LEAD_URL)
        self.assertEqual(webhooks.resolve("lead_sync").url, LEAD_URL)
        self.assertEqual(webhooks.resolve("lead_sync").source, "legacy")
        WebhookConfig.objects.filter(key="lead_sync").update(url=URL_A)
        self.assertEqual(webhooks.resolve("lead_sync").url, URL_A)
        self.assertEqual(webhooks.resolve("lead_sync").source, "database")

    def test_payload_structure_and_destination_are_unchanged(self):
        lead = self.make_lead()
        WebhookConfig.objects.filter(key="lead_sync").update(url=LEAD_URL)
        with mock.patch("requests.post", return_value=ok_response()) as post:
            ok, error = n8n_integration.send_lead_to_n8n(lead)
        self.assertTrue(ok, error)
        self.assertEqual(post.call_args.args[0], LEAD_URL)
        payload = post.call_args.kwargs["json"]
        for key in ("lead_id", "lead_reference_id", "date", "name", "contact_no", "work_profile", "income", "requirement",
                    "loan_amount", "bank_calling", "status", "reference_by", "assigned_to", "event", "idempotency_key",
                    "is_new_lead", "sheet_tab"):
            self.assertIn(key, payload)
        self.assertEqual(payload["event"], "lead_upsert")
        self.assertEqual(payload["lead_id"], lead.pk)
        self.assertEqual(post.call_args.kwargs["headers"]["Idempotency-Key"], payload["idempotency_key"])
        row = self.row("lead_sync")
        self.assertEqual(row.last_status, "success")
        self.assertIsNotNone(row.last_success_at)

    def test_disabling_the_workflow_stops_lead_sync_without_losing_the_lead(self):
        lead = self.make_lead()
        WebhookConfig.objects.filter(key="lead_sync").update(is_enabled=False)
        with mock.patch("requests.post") as post:
            ok, error = n8n_integration.send_lead_to_n8n(lead)
            self.assertEqual(lead_sync.drain_due_events(min_interval=0), 0)
        post.assert_not_called()
        self.assertFalse(ok)
        self.assertTrue(Lead.objects.filter(pk=lead.pk).exists())

    def test_legacy_switch_still_turns_lead_sync_off(self):
        lead = self.make_lead()
        set_setting("n8n_enabled", False)
        with mock.patch("requests.post") as post:
            ok, _ = n8n_integration.send_lead_to_n8n(lead)
        post.assert_not_called()
        self.assertFalse(ok)

    @override_settings(N8N_LEAD_WEBHOOK_URL="")
    def test_missing_lead_sync_url_is_a_clear_error(self):
        lead = self.make_lead()
        with mock.patch("requests.post") as post:
            ok, error = n8n_integration.send_lead_to_n8n(lead)
        post.assert_not_called()
        self.assertFalse(ok)
        self.assertIn("not configured", error)

    def test_delivery_errors_stored_on_the_lead_do_not_contain_the_webhook_secret(self):
        lead = self.make_lead()
        WebhookConfig.objects.filter(key="lead_sync").update(url=LEAD_URL)
        exc = requests.exceptions.ConnectionError(f"HTTPSConnectionPool: Max retries with url: /webhook/lead-{SECRET} ({LEAD_URL})")
        with mock.patch("requests.post", side_effect=exc):
            ok, error = n8n_integration.send_lead_to_n8n(lead)
        lead.refresh_from_db()
        self.assertFalse(ok)
        self.assertNotIn(SECRET, error)
        self.assertNotIn(SECRET, lead.n8n_error)
        self.assertNotIn(SECRET, self.row("lead_sync").last_error)
        self.assertEqual(self.row("lead_sync").last_status, "failed")

    def test_http_500_is_recorded_as_a_failed_delivery(self):
        lead = self.make_lead()
        WebhookConfig.objects.filter(key="lead_sync").update(url=LEAD_URL)
        with mock.patch("requests.post", return_value=error_response(500)):
            ok, error = n8n_integration.send_lead_to_n8n(lead)
        self.assertFalse(ok)
        self.assertNotIn(SECRET, error)
        self.assertEqual(self.row("lead_sync").last_http_status, 500)

    def test_saving_lead_sync_keeps_the_previous_releases_settings_in_step(self):
        self.save("lead_sync", url=LEAD_URL, enabled="on")
        self.assertEqual(Setting.objects.get(key="n8n_webhook_url").value, LEAD_URL)
        self.assertEqual(Setting.objects.get(key="n8n_enabled").value, "1")
        self.save("lead_sync", url="")                                     # unchecked -> disabled
        self.assertEqual(Setting.objects.get(key="n8n_enabled").value, "0")
        self.assertEqual(Setting.objects.get(key="n8n_webhook_url").value, LEAD_URL)   # URL untouched when not changed


class DataMigration(Base):
    def seed_module(self):
        return importlib.import_module("crm.migrations.0032_seed_webhook_configs")

    def test_seed_carries_over_the_existing_lead_sync_configuration(self):
        WebhookConfig.objects.all().delete()
        set_setting("n8n_webhook_url", LEAD_URL)
        set_setting("n8n_enabled", False)
        self.seed_module().seed(django_apps, None)
        self.assertEqual(WebhookConfig.objects.count(), 10)
        lead = self.row("lead_sync")
        self.assertEqual(lead.url, LEAD_URL)
        self.assertFalse(lead.is_enabled)
        self.assertTrue(lead.is_system)
        self.assertEqual(self.row("password_reset_email").url, "")
        self.assertFalse(self.row("custom_workflow_1").is_system)
        self.assertEqual(Setting.objects.get(key="n8n_webhook_url").value, LEAD_URL)   # legacy rows untouched

    def test_seed_is_idempotent_and_never_overwrites_an_admin_edit(self):
        WebhookConfig.objects.filter(key="lead_sync").update(url=URL_A, name="My Lead Sync")
        self.seed_module().seed(django_apps, None)
        row = self.row("lead_sync")
        self.assertEqual((row.url, row.name), (URL_A, "My Lead Sync"))
        self.assertEqual(WebhookConfig.objects.count(), 10)

    def test_seed_with_no_legacy_settings_defaults_to_enabled_and_blank(self):
        WebhookConfig.objects.all().delete()
        Setting.objects.filter(key__in=["n8n_webhook_url", "n8n_enabled"]).delete()
        self.seed_module().seed(django_apps, None)
        lead = self.row("lead_sync")
        self.assertEqual(lead.url, "")
        self.assertTrue(lead.is_enabled)

    def test_unseed_removes_only_the_seeded_rows(self):
        self.admin_c.post(reverse("webhook_create"), {"name": "Mine", "url": URL_A})
        self.seed_module().unseed(django_apps, None)
        self.assertEqual(list(WebhookConfig.objects.values_list("key", flat=True)), ["mine"])

    def test_model_state_matches_the_migrations(self):
        call_command("makemigrations", "crm", "--check", "--dry-run", verbosity=0)
