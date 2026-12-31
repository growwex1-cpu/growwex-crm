"""
Engage AI Phase 03 tests: WhatsApp Cloud API settings, secrets, connection, webhook, guarded sending, dashboard.

NOT YET EXECUTED under Django (no Django in the authoring sandbox). The Django-free building blocks are covered and WERE
executed by engage/tests_whatsapp_pure.py. Run all with:
    python manage.py test engage --settings=kota_money.settings_test
Meta is always mocked; any real HTTP attempt fails the test.
"""
import datetime
import hashlib
import hmac
import json
import os
from unittest import mock

import requests
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from crm.models import AuditLog, Contact

from . import dashboard
from .models import WhatsAppApiError, WhatsAppConfig, WhatsAppMessage, WhatsAppWebhookEvent
from .tests import EngageBase
from .whatsapp import crypto, gateway, service
from .whatsapp.client import GraphError

TOKEN = "EAAGlongLivedAccessToken0123456789"
APP_SECRET = "appsecret_0123456789abcdef"
VERIFY = "verify-token-0123456789"
PHONE_ID, WABA_ID = "100200300400", "900800700600"
RECIPIENT = "919876543210"
URL = "engage:whatsapp_webhook"


class FakeClient:
    """Stands in for GraphClient. Behaviour is set per test through class attributes."""
    phone = {"display_phone_number": "+91 98000 00000", "verified_name": "Acme Traders", "quality_rating": "GREEN"}
    waba = {"id": WABA_ID, "name": "Acme WABA"}
    templates = [{"name": "order_update", "status": "APPROVED", "language": "en_US"}]
    send_result = {"messages": [{"id": "wamid.SENT1"}]}
    fail = {}            # method name -> exception to raise
    instances = []

    def __init__(self, token, version="v23.0", **kw):
        self.token, self.version, self.calls = token, version, []
        FakeClient.instances.append(self)

    def _go(self, name, *a):
        self.calls.append((name, a))
        if name in self.fail:
            raise self.fail[name]

    def get_phone_number(self, pid):
        self._go("get_phone_number", pid); return dict(self.phone)

    def get_waba(self, wid):
        self._go("get_waba", wid); return dict(self.waba)

    def get_template(self, wid, name):
        self._go("get_template", wid, name); return {"data": list(self.templates)}

    def send_template(self, pid, to, name, lang, comps=None):
        self._go("send_template", pid, to, name, lang, comps); return dict(self.send_result)

    def send_text(self, pid, to, body):
        self._go("send_text", pid, to, body); return dict(self.send_result)


class WaBase(EngageBase):
    def setUp(self):
        super().setUp()
        FakeClient.fail, FakeClient.instances = {}, []
        FakeClient.templates = [{"name": "order_update", "status": "APPROVED", "language": "en_US"}]
        env = mock.patch.dict(os.environ, {"ENGAGE_ENCRYPTION_KEY": crypto.generate_key()})
        env.start(); self.addCleanup(env.stop)
        for var in ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_APP_SECRET", "WHATSAPP_VERIFY_TOKEN"):
            os.environ.pop(var, None)
        fake = mock.patch("engage.whatsapp.service.GraphClient", FakeClient)
        fake.start(); self.addCleanup(fake.stop)
        os.environ.pop("WHATSAPP_N8N_FORWARD_URL", None)
        os.environ["WHATSAPP_FORWARDING"] = "off"      # Phase 03 tests that are not about fan-out run with n8n forwarding explicitly off
        sync = mock.patch.object(gateway, "ASYNC", False)      # run the forward dispatcher inline (no threads in tests)
        sync.start(); self.addCleanup(sync.stop)
        net = mock.patch.object(requests.Session, "request", side_effect=AssertionError("real HTTP attempted in a test"))
        net.start(); self.addCleanup(net.stop)

    def form(self, **over):
        data = {"waba_id": WABA_ID, "phone_number_id": PHONE_ID, "app_id": "5550001112", "graph_version": "v23.0",
                "access_token": TOKEN, "app_secret": APP_SECRET, "verify_token": VERIFY, "test_recipients": "+91 98765 43210"}
        data.update(over)
        return data

    def configure(self, connected=True, **over):
        cfg, errors, _ = service.save_credentials(self.admin, self.form(**over))
        self.assertEqual(errors, [])
        if connected:
            cfg.connection_status = WhatsAppConfig.STATUS_CONNECTED
            cfg.save()
        return cfg

    def manager_client(self):
        return self.login_staff_with("engage_manage")

    # webhook helpers
    def post_hook(self, payload, secret=APP_SECRET, client=None, signed=True, raw=None):
        body = raw if raw is not None else json.dumps(payload).encode()
        extra = {"HTTP_X_HUB_SIGNATURE_256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()} if signed else {}
        return (client or Client()).post(reverse(URL), data=body, content_type="application/json", **extra)

    @staticmethod
    def wa_payload(messages=None, statuses=None, phone_id=PHONE_ID):
        value = {"messaging_product": "whatsapp", "metadata": {"display_phone_number": "919800000000", "phone_number_id": phone_id}}
        if messages: value["messages"] = messages
        if statuses: value["statuses"] = statuses
        return {"object": "whatsapp_business_account", "entry": [{"id": WABA_ID, "changes": [{"field": "messages", "value": value}]}]}

    @staticmethod
    def inbound(wamid="wamid.IN1", frm=RECIPIENT, ts=None, text="Hello"):
        return {"from": frm, "id": wamid, "timestamp": str(ts or int(timezone.now().timestamp())), "type": "text", "text": {"body": text}}

    @staticmethod
    def status(wamid, st, ts=None, **extra):
        return {"id": wamid, "status": st, "timestamp": str(ts or int(timezone.now().timestamp())), "recipient_id": RECIPIENT, **extra}

    def outbound(self, wamid="wamid.OUT1", status="sent", **kw):
        return WhatsAppMessage.objects.create(direction="out", wamid=wamid, wa_id=RECIPIENT, status=status, is_test=True,
                                              sent_at=timezone.now(), **kw)


# ------------------------------------------------------------- permissions
class PermissionTests(WaBase):
    POSTS = ("whatsapp_save", "whatsapp_test", "whatsapp_verify_token", "whatsapp_send_template", "whatsapp_send_text")

    def test_anonymous_is_redirected_to_login(self):
        c = Client()
        self.assertIn(reverse("login"), c.get(reverse("engage:whatsapp_cloud_api"))["Location"])
        for name in self.POSTS:
            self.assertEqual(c.post(reverse(f"engage:{name}")).status_code, 302, name)

    def test_member_with_only_engage_view_is_forbidden_everywhere(self):
        c = self.login_staff_with("engage_view")
        self.assertEqual(c.get(reverse("engage:whatsapp_cloud_api")).status_code, 403)
        for name in self.POSTS:
            self.assertEqual(c.post(reverse(f"engage:{name}"), self.form()).status_code, 403, name)
        self.assertFalse(WhatsAppConfig.objects.exists())          # nothing was written

    def test_member_cannot_change_settings_even_with_a_crafted_post(self):
        self.configure(connected=False)
        c = self.login_staff_with("engage_view")
        c.post(reverse("engage:whatsapp_save"), self.form(waba_id="111111111"))
        self.assertEqual(WhatsAppConfig.objects.get().waba_id, WABA_ID)

    def test_admin_and_engage_manage_can_open(self):
        self.assertEqual(self.admin_c.get(reverse("engage:whatsapp_cloud_api")).status_code, 200)
        self.assertEqual(self.manager_client().get(reverse("engage:whatsapp_cloud_api")).status_code, 200)

    def test_navigation_hides_the_module_from_members(self):
        member_html = self.login_staff_with("engage_view").get(reverse("engage:overview")).content.decode()
        self.assertNotIn("/engage/whatsapp-cloud-api/", member_html)
        self.assertIn("/engage/whatsapp-cloud-api/", self.admin_c.get(reverse("engage:overview")).content.decode())

    def test_post_endpoints_require_csrf(self):
        c = Client(enforce_csrf_checks=True)
        c.force_login(self.admin)
        self.assertEqual(c.post(reverse("engage:whatsapp_save"), self.form()).status_code, 403)

    def test_get_is_not_allowed_on_action_endpoints(self):
        for name in self.POSTS:
            self.assertEqual(self.admin_c.get(reverse(f"engage:{name}")).status_code, 405, name)


# ----------------------------------------------------------- secrets / UI
class SecretHandlingTests(WaBase):
    def test_secrets_are_encrypted_at_rest(self):
        cfg = self.configure(connected=False)
        for field, plain in (("access_token_enc", TOKEN), ("app_secret_enc", APP_SECRET), ("verify_token_enc", VERIFY)):
            stored = getattr(cfg, field)
            self.assertNotIn(plain, stored)
            self.assertEqual(crypto.decrypt(stored), plain)
        self.assertEqual((cfg.access_token_last4, cfg.app_secret_last4), (TOKEN[-4:], APP_SECRET[-4:]))

    def test_secrets_never_appear_in_any_response(self):
        r = self.admin_c.post(reverse("engage:whatsapp_save"), self.form(), follow=True)
        page = self.admin_c.get(reverse("engage:whatsapp_cloud_api"))
        for resp in (r, page):
            html = resp.content.decode()
            for secret in (TOKEN, APP_SECRET, VERIFY):
                self.assertNotIn(secret, html)
        self.assertContains(page, "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022" + TOKEN[-4:])
        self.assertNotContains(page, "value=\"" + TOKEN)

    def test_secrets_never_reach_the_audit_log(self):
        self.admin_c.post(reverse("engage:whatsapp_save"), self.form())
        blob = json.dumps(list(AuditLog.objects.values("summary", "details")))
        for secret in (TOKEN, APP_SECRET, VERIFY):
            self.assertNotIn(secret, blob)
        self.assertTrue(AuditLog.objects.filter(action="engage_whatsapp_config").exists())

    def test_blank_secret_fields_keep_the_stored_values(self):
        self.configure(connected=False)
        self.admin_c.post(reverse("engage:whatsapp_save"), self.form(access_token="", app_secret="", verify_token="", app_id="5550001113"))
        cfg = WhatsAppConfig.objects.get()
        self.assertEqual(service.get_secret(cfg, "access_token"), TOKEN)
        self.assertEqual(cfg.app_id, "5550001113")

    def test_invalid_input_saves_nothing_and_explains(self):
        r = self.admin_c.post(reverse("engage:whatsapp_save"), self.form(waba_id="abc", graph_version="latest"), follow=True)
        self.assertContains(r, "digits only")
        self.assertContains(r, "v23.0")
        self.assertEqual(WhatsAppConfig.objects.filter(waba_id=WABA_ID).count(), 0)

    def test_cannot_store_secrets_without_an_encryption_key(self):
        with mock.patch.dict(os.environ, {"ENGAGE_ENCRYPTION_KEY": ""}):
            r = self.admin_c.post(reverse("engage:whatsapp_save"), self.form(), follow=True)
        self.assertContains(r, "ENGAGE_ENCRYPTION_KEY")
        cfg = WhatsAppConfig.objects.first()
        self.assertTrue(cfg is None or cfg.access_token_enc == "")

    def test_environment_secrets_take_precedence_and_are_not_displayed(self):
        self.configure(connected=False)
        with mock.patch.dict(os.environ, {"WHATSAPP_ACCESS_TOKEN": "EAAenvTOKEN9999999999999"}):
            self.assertEqual(service.get_secret(WhatsAppConfig.objects.get(), "access_token"), "EAAenvTOKEN9999999999999")
            html = self.admin_c.get(reverse("engage:whatsapp_cloud_api")).content.decode()
        self.assertNotIn("EAAenvTOKEN9999999999999", html)
        self.assertIn("Provided by the server environment", html)

    def test_changing_the_token_resets_connection_status(self):
        self.configure(connected=True)
        self.admin_c.post(reverse("engage:whatsapp_save"), self.form(access_token="EAAnewTokenValue0123456789"))
        self.assertEqual(WhatsAppConfig.objects.get().connection_status, "unknown")

    def test_saving_does_not_claim_connected(self):
        self.admin_c.post(reverse("engage:whatsapp_save"), self.form())
        r = self.admin_c.get(reverse("engage:whatsapp_cloud_api"))
        self.assertEqual(r.context["wa_status"], "unverified")
        self.assertNotContains(r, "eg-badge-success\">Connected")

    def test_verify_token_is_shown_once_stored_encrypted_and_not_cached(self):
        r = self.admin_c.post(reverse("engage:whatsapp_verify_token"))
        token = r.context["one_time_token"]
        self.assertGreaterEqual(len(token), 20)
        self.assertEqual(r["Cache-Control"], "no-store")
        cfg = WhatsAppConfig.objects.get()
        self.assertNotIn(token, cfg.verify_token_enc)
        self.assertEqual(service.get_secret(cfg, "verify_token"), token)
        self.assertNotContains(self.admin_c.get(reverse("engage:whatsapp_cloud_api")), token)

    def test_logs_never_contain_secrets(self):
        with self.assertLogs("engage.whatsapp", level="DEBUG") as cm:
            FakeClient.fail = {"get_phone_number": GraphError("Invalid token " + TOKEN, status=401, code=190)}
            self.configure(connected=False)
            service.check_connection(WhatsAppConfig.objects.get())
            import logging; logging.getLogger("engage.whatsapp").warning("sentinel")
        self.assertNotIn(TOKEN, "\n".join(cm.output))


# ---------------------------------------------------------- connection test
class ConnectionTests(WaBase):
    def run_test(self):
        return self.admin_c.post(reverse("engage:whatsapp_test"), follow=True)

    def test_success_marks_connected_and_stores_phone_details(self):
        self.configure(connected=False)
        r = self.run_test()
        cfg = WhatsAppConfig.objects.get()
        self.assertEqual((cfg.connection_status, cfg.display_phone_number, cfg.verified_name), ("connected", "+91 98000 00000", "Acme Traders"))
        self.assertIsNotNone(cfg.last_success_at)
        self.assertContains(r, "Connected to the WhatsApp Cloud API")
        self.assertEqual(r.context["wa_status"], "connected")
        self.assertEqual(FakeClient.instances[0].token, TOKEN)           # the real stored token was used server-side

    def test_failure_marks_error_without_leaking_the_token(self):
        self.configure(connected=False)
        FakeClient.fail = {"get_phone_number": GraphError(f"Invalid OAuth access token {TOKEN}", status=401, code=190, fbtrace_id="T1")}
        r = self.run_test()
        cfg = WhatsAppConfig.objects.get()
        self.assertEqual(cfg.connection_status, "error")
        self.assertNotIn(TOKEN, cfg.last_error)
        self.assertNotIn(TOKEN, r.content.decode())
        self.assertEqual(r.context["wa_status"], "error")
        self.assertTrue(WhatsAppApiError.objects.filter(code="190").exists())
        self.assertNotIn(TOKEN, WhatsAppApiError.objects.get().message)

    def test_timeout_is_handled(self):
        self.configure(connected=False)
        FakeClient.fail = {"get_phone_number": GraphError("Meta did not answer in time.", kind="timeout", transient=True)}
        r = self.run_test()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(WhatsAppConfig.objects.get().connection_status, "error")
        self.assertContains(r, "did not answer in time")

    def test_bad_waba_id_is_a_failure_even_if_the_phone_lookup_worked(self):
        self.configure(connected=False)
        FakeClient.fail = {"get_waba": GraphError("Unsupported get request", status=400, code=100)}
        self.run_test()
        self.assertEqual(WhatsAppConfig.objects.get().connection_status, "error")

    def test_without_credentials_nothing_is_called(self):
        r = self.run_test()
        self.assertContains(r, "Save the WABA ID")
        self.assertEqual(FakeClient.instances, [])

    def test_undecryptable_token_is_reported_not_crashed(self):
        self.configure(connected=False)
        with mock.patch.dict(os.environ, {"ENGAGE_ENCRYPTION_KEY": crypto.generate_key()}):
            r = self.run_test()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(WhatsAppConfig.objects.get().connection_status, "error")

    def test_api_error_log_is_capped(self):
        for i in range(60):
            service.record_api_error("op", GraphError(f"e{i}", status=500))
        self.assertEqual(WhatsAppApiError.objects.count(), service.KEEP_API_ERRORS)


# ------------------------------------------------------------------ webhook
class WebhookVerificationTests(WaBase):
    def get_hook(self, **params):
        return Client().get(reverse(URL), params)

    def test_valid_handshake_returns_the_challenge_and_records_verification(self):
        self.configure(connected=False)
        r = self.get_hook(**{"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "1158201444"})
        self.assertEqual((r.status_code, r.content), (200, b"1158201444"))
        self.assertIsNotNone(WhatsAppConfig.objects.get().webhook_verified_at)

    def test_invalid_handshakes_are_rejected(self):
        self.configure(connected=False)
        for params in ({"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "1"},
                       {"hub.mode": "unsubscribe", "hub.verify_token": VERIFY, "hub.challenge": "1"},
                       {"hub.mode": "subscribe", "hub.verify_token": VERIFY},
                       {}):
            self.assertEqual(self.get_hook(**params).status_code, 403, params)
        self.assertIsNone(WhatsAppConfig.objects.get().webhook_verified_at)

    def test_unconfigured_system_never_verifies(self):
        self.assertEqual(self.get_hook(**{"hub.mode": "subscribe", "hub.verify_token": "", "hub.challenge": "1"}).status_code, 403)

    def test_other_methods_not_allowed(self):
        self.assertEqual(Client().put(reverse(URL)).status_code, 405)


class WebhookSecurityTests(WaBase):
    def setUp(self):
        super().setUp()
        self.configure(connected=False)

    def test_invalid_signature_is_rejected_and_nothing_is_stored(self):
        p = self.wa_payload(messages=[self.inbound()])
        self.assertEqual(self.post_hook(p, secret="the-wrong-secret-0123456").status_code, 403)
        self.assertEqual(self.post_hook(p, signed=False).status_code, 403)
        self.assertEqual((WhatsAppMessage.objects.count(), WhatsAppWebhookEvent.objects.count()), (0, 0))

    def test_no_configured_app_secret_means_everything_is_rejected(self):
        WhatsAppConfig.objects.update(app_secret_enc="", app_secret_last4="")
        self.assertEqual(self.post_hook(self.wa_payload(messages=[self.inbound()])).status_code, 403)

    def test_tampered_body_is_rejected(self):
        body = json.dumps(self.wa_payload(messages=[self.inbound()])).encode()
        sig = "sha256=" + hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        r = Client().post(reverse(URL), data=body.replace(b"Hello", b"Hacked"), content_type="application/json", HTTP_X_HUB_SIGNATURE_256=sig)
        self.assertEqual(r.status_code, 403)

    def test_malformed_json_with_valid_signature_is_400(self):
        self.assertEqual(self.post_hook(None, raw=b"{not json").status_code, 400)
        self.assertEqual(self.post_hook(None, raw=b"\xff\xfe").status_code, 400)

    def test_unknown_object_or_field_is_acknowledged_and_ignored(self):
        for payload in ({"object": "page", "entry": []}, [], {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "account_update", "value": {}}]}]}):
            r = self.post_hook(payload)
            self.assertEqual(r.status_code, 200)
        self.assertEqual(WhatsAppMessage.objects.count(), 0)

    def test_signature_is_the_authentication_so_csrf_is_not_required(self):
        c = Client(enforce_csrf_checks=True)
        self.assertEqual(self.post_hook(self.wa_payload(messages=[self.inbound()]), client=c).status_code, 200)

    def test_oversized_body_is_refused(self):
        r = Client().post(reverse(URL), data=b"{}", content_type="application/json", CONTENT_LENGTH="5000000")
        self.assertEqual(r.status_code, 413)

    def test_events_for_another_phone_number_are_ignored(self):
        self.post_hook(self.wa_payload(messages=[self.inbound()], phone_id="999999999"))
        self.assertEqual(WhatsAppMessage.objects.count(), 0)

    def test_local_processing_failure_is_contained_and_retried_from_the_stored_event(self):
        with mock.patch("engage.whatsapp.service.process_events", side_effect=RuntimeError("db down")):
            r = self.post_hook(self.wa_payload(messages=[self.inbound()]))
        self.assertEqual(r.status_code, 200)                       # the event is durable, so Meta is told it was received
        from .models import WhatsAppRawEvent
        ev = WhatsAppRawEvent.objects.get()
        self.assertEqual((ev.local_status, WhatsAppMessage.objects.count()), ("failed", 0))
        gateway.dispatch_due()                                     # the sweep re-processes from the stored bytes
        ev.refresh_from_db()
        self.assertEqual((ev.local_status, WhatsAppMessage.objects.count()), ("done", 1))

    def test_failure_to_store_the_event_returns_500_so_meta_retries(self):
        with mock.patch("engage.whatsapp.gateway.WhatsAppRawEvent.objects.get_or_create", side_effect=RuntimeError("db down")):
            self.assertEqual(self.post_hook(self.wa_payload(messages=[self.inbound()])).status_code, 500)
        self.assertEqual(self.post_hook(self.wa_payload(messages=[self.inbound()])).status_code, 200)
        self.assertEqual(WhatsAppMessage.objects.count(), 1)


class WebhookProcessingTests(WaBase):
    def setUp(self):
        super().setUp()
        self.configure(connected=False)

    def test_incoming_text_is_stored_and_never_triggers_a_send(self):
        r = self.post_hook(self.wa_payload(messages=[self.inbound(text="Price please")]))
        self.assertEqual(r.status_code, 200)
        m = WhatsAppMessage.objects.get()
        self.assertEqual((m.direction, m.wa_id, m.body, m.status, m.wamid), ("in", RECIPIENT, "Price please", "received", "wamid.IN1"))
        self.assertEqual([c for i in FakeClient.instances for c in i.calls], [])           # nothing was sent
        self.assertIsNotNone(WhatsAppConfig.objects.get().last_webhook_at)

    def test_duplicate_delivery_is_processed_once(self):
        p = self.wa_payload(messages=[self.inbound()], statuses=[self.status("wamid.OUT1", "sent")])
        self.outbound()
        self.assertEqual(self.post_hook(p).json()["status"], "ok")
        self.assertEqual(self.post_hook(p).json()["status"], "duplicate")           # identical request: stored once
        # a DIFFERENT request carrying the same message id (e.g. re-sent with extra fields) is stopped by the event ledger
        p2 = self.wa_payload(messages=[self.inbound()], statuses=[self.status("wamid.OUT1", "sent")])
        p2["entry"][0]["id"] = "other"
        self.post_hook(p2)
        self.assertEqual(WhatsAppMessage.objects.filter(direction="in").count(), 1)
        self.assertEqual(WhatsAppWebhookEvent.objects.count(), 2)

    def test_status_progression_sent_delivered_read(self):
        self.outbound(status="sent")
        for st in ("delivered", "read"):
            self.post_hook(self.wa_payload(statuses=[self.status("wamid.OUT1", st)]))
        m = WhatsAppMessage.objects.get(wamid="wamid.OUT1")
        self.assertEqual(m.status, "read")
        self.assertIsNotNone(m.delivered_at); self.assertIsNotNone(m.read_at)

    def test_out_of_order_status_never_regresses(self):
        self.outbound(status="sent")
        self.post_hook(self.wa_payload(statuses=[self.status("wamid.OUT1", "read")]))
        self.post_hook(self.wa_payload(statuses=[self.status("wamid.OUT1", "delivered")]))
        m = WhatsAppMessage.objects.get(wamid="wamid.OUT1")
        self.assertEqual(m.status, "read")
        self.assertIsNotNone(m.delivered_at)          # the late event still fills its timestamp

    def test_failed_status_records_the_error(self):
        self.outbound(status="sent")
        self.post_hook(self.wa_payload(statuses=[self.status("wamid.OUT1", "failed", errors=[{"code": 131047, "title": "Re-engagement message"}])]))
        m = WhatsAppMessage.objects.get(wamid="wamid.OUT1")
        self.assertEqual((m.status, m.error_code, m.error_message), ("failed", "131047", "Re-engagement message"))
        self.assertIsNotNone(m.failed_at)

    def test_failed_after_delivered_does_not_undo_delivery(self):
        self.outbound(status="delivered")
        self.post_hook(self.wa_payload(statuses=[self.status("wamid.OUT1", "failed")]))
        self.assertEqual(WhatsAppMessage.objects.get(wamid="wamid.OUT1").status, "delivered")

    def test_status_for_unknown_message_is_parked_and_reconciled_later(self):
        r = self.post_hook(self.wa_payload(statuses=[self.status("wamid.LATE", "delivered")]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(WhatsAppMessage.objects.count(), 0)                  # nothing invented
        self.assertFalse(WhatsAppWebhookEvent.objects.get().applied)
        msg = self.outbound(wamid="wamid.LATE", status="sent")
        service._reconcile(msg)
        msg.refresh_from_db()
        self.assertEqual(msg.status, "delivered")
        self.assertTrue(WhatsAppWebhookEvent.objects.get().applied)

    def test_contact_is_linked_only_when_unambiguous_and_never_created(self):
        before = Contact.objects.count()
        one = Contact.objects.create(name="Asha", phone="98765 43210", phone_normalized="9876543210")
        self.post_hook(self.wa_payload(messages=[self.inbound("wamid.A")]))
        self.assertEqual(WhatsAppMessage.objects.get(wamid="wamid.A").contact_id, one.pk)
        Contact.objects.create(name="Dup", phone="98765 43210", phone_normalized="9876543210")
        self.post_hook(self.wa_payload(messages=[self.inbound("wamid.B")]))
        self.assertIsNone(WhatsAppMessage.objects.get(wamid="wamid.B").contact_id)
        self.post_hook(self.wa_payload(messages=[self.inbound("wamid.C", frm="14155550100")]))
        self.assertEqual(Contact.objects.count(), before + 2)                   # no contact was created by webhooks

    def test_non_text_message_stores_type_only(self):
        self.post_hook(self.wa_payload(messages=[{"from": RECIPIENT, "id": "wamid.IMG", "timestamp": "1700000000", "type": "image", "image": {"id": "x", "caption": "secret"}}]))
        m = WhatsAppMessage.objects.get(wamid="wamid.IMG")
        self.assertEqual((m.message_type, m.body), ("image", ""))


# ------------------------------------------------------------- sending
class SendGuardTests(WaBase):
    def setUp(self):
        super().setUp()
        self.cfg = self.configure(connected=True)

    def send_t(self, to="+91 98765 43210", name="order_update", lang="en_US", params=("Rahul",)):
        return service.send_test_template(self.admin, to, name, lang, list(params))

    def test_approved_template_to_authorised_recipient_is_sent_and_tracked(self):
        m = self.send_t()
        self.assertEqual((m.wamid, m.status, m.direction, m.is_test, m.wa_id, m.template_name), ("wamid.SENT1", "sent", "out", True, RECIPIENT, "order_update"))
        names = [c[0] for c in FakeClient.instances[-1].calls]
        self.assertEqual(names, ["get_template", "send_template"])
        args = FakeClient.instances[-1].calls[-1][1]
        self.assertEqual(args[1:4], (RECIPIENT, "order_update", "en_US"))
        self.assertEqual(args[4], [{"type": "body", "parameters": [{"type": "text", "text": "Rahul"}]}])

    def test_unapproved_or_missing_template_is_never_sent(self):
        for templates in ([{"name": "order_update", "status": "PENDING", "language": "en_US"}],
                          [{"name": "order_update", "status": "REJECTED", "language": "en_US"}],
                          [{"name": "order_update", "status": "APPROVED", "language": "hi"}], []):
            FakeClient.templates = templates
            with self.assertRaises(service.SendRefused):
                self.send_t()
        self.assertFalse(any(c[0] == "send_template" for i in FakeClient.instances for c in i.calls))
        self.assertEqual(WhatsAppMessage.objects.count(), 0)

    def test_lookup_failure_fails_closed(self):
        FakeClient.fail = {"get_template": GraphError("down", status=500, transient=True)}
        with self.assertRaises(service.SendRefused) as cm:
            self.send_t()
        self.assertIn("Nothing was sent", str(cm.exception))

    def test_unauthorised_recipient_is_refused_even_if_it_is_a_crm_contact(self):
        Contact.objects.create(name="Customer", phone="99999 88888", phone_normalized="9999988888")
        with self.assertRaises(service.SendRefused) as cm:
            self.send_t(to="+91 99999 88888")
        self.assertIn("authorised", str(cm.exception))
        self.assertEqual(WhatsAppMessage.objects.count(), 0)

    def test_must_be_connected_first(self):
        WhatsAppConfig.objects.update(connection_status="unknown")
        with self.assertRaises(service.SendRefused):
            self.send_t()

    def test_invalid_template_inputs(self):
        for kw in ({"name": "Bad Name"}, {"lang": "english"}, {"params": ["x"] * 11}, {"to": "12345"}):
            with self.assertRaises(service.SendRefused):
                self.send_t(**kw)

    def test_hourly_limit(self):
        for i in range(service.MAX_TEST_SENDS_PER_HOUR):
            WhatsAppMessage.objects.create(direction="out", wa_id=RECIPIENT, status="sent", is_test=True, wamid=f"wamid.L{i}")
        with self.assertRaises(service.SendRefused) as cm:
            self.send_t()
        self.assertIn("limit", str(cm.exception))

    def test_meta_failure_is_recorded_and_surfaced_without_secrets(self):
        FakeClient.fail = {"send_template": GraphError(f"Param invalid {TOKEN}", status=400, code=132000)}
        with self.assertRaises(service.SendRefused) as cm:
            self.send_t()
        self.assertNotIn(TOKEN, str(cm.exception))
        m = WhatsAppMessage.objects.get()
        self.assertEqual((m.status, m.wamid, m.error_code), ("failed", None, "132000"))
        self.assertNotIn(TOKEN, m.error_message)

    def test_unknown_outcome_tells_the_admin_not_to_blindly_retry(self):
        FakeClient.fail = {"send_template": GraphError("no answer", kind="timeout", transient=True, outcome_unknown=True)}
        with self.assertRaises(service.SendRefused) as cm:
            self.send_t()
        self.assertIn("unknown", str(cm.exception).lower())

    def test_status_that_arrived_before_the_message_id_is_applied_on_send(self):
        WhatsAppWebhookEvent.objects.create(dedupe_key="status:wamid.SENT1:delivered", kind="status", wamid="wamid.SENT1",
                                            status_value="delivered", event_at=timezone.now(), applied=False)
        self.assertEqual(self.send_t().status, "delivered")

    def test_send_endpoints_report_refusals_to_the_admin(self):
        r = self.admin_c.post(reverse("engage:whatsapp_send_template"), {"to": "+91 90000 00000", "template_name": "order_update", "language": "en_US"}, follow=True)
        self.assertContains(r, "not an authorised test recipient")
        r = self.admin_c.post(reverse("engage:whatsapp_send_template"), {"to": "+91 98765 43210", "template_name": "order_update", "language": "en_US", "param": ["Rahul", ""]}, follow=True)
        self.assertContains(r, "accepted by WhatsApp")


class SessionWindowTests(WaBase):
    def setUp(self):
        super().setUp()
        self.configure(connected=True)

    def hours_ago(self, h):
        return timezone.now() - datetime.timedelta(hours=h)

    def inbound_at(self, h):
        WhatsAppMessage.objects.create(direction="in", wa_id=RECIPIENT, wamid=f"wamid.W{h}", status="received", provider_at=self.hours_ago(h))

    def test_text_is_refused_when_the_customer_never_wrote(self):
        with self.assertRaises(service.SendRefused) as cm:
            service.send_test_text(self.admin, RECIPIENT, "hello")
        self.assertIn("24-hour", str(cm.exception))
        self.assertFalse(any(c[0] == "send_text" for i in FakeClient.instances for c in i.calls))

    def test_text_is_refused_after_24_hours(self):
        self.inbound_at(25)
        with self.assertRaises(service.SendRefused):
            service.send_test_text(self.admin, RECIPIENT, "hello")

    def test_text_is_allowed_inside_the_window(self):
        self.inbound_at(23)
        m = service.send_test_text(self.admin, RECIPIENT, "hello")
        self.assertEqual((m.status, m.message_type, m.body), ("sent", "text", "hello"))

    def test_window_helper_boundaries(self):
        self.assertFalse(service.window_open(RECIPIENT))
        self.inbound_at(1)
        self.assertTrue(service.window_open(RECIPIENT))
        self.assertFalse(service.window_open("919000000000"))                  # another number has no window

    def test_an_outbound_message_never_opens_the_window(self):
        WhatsAppMessage.objects.create(direction="out", wa_id=RECIPIENT, wamid="wamid.O", status="sent", provider_at=self.hours_ago(1))
        self.assertFalse(service.window_open(RECIPIENT))

    def test_empty_or_oversized_text_refused(self):
        self.inbound_at(1)
        for body in ("", "   ", "x" * 1001):
            with self.assertRaises(service.SendRefused):
                service.send_test_text(self.admin, RECIPIENT, body)


# --------------------------------------------------------------- dashboard
class DashboardIntegrationTests(WaBase):
    def kpi(self, r, key):
        return next(k for k in r.context["kpis"] if k["key"] == key)

    def get(self, client=None, **p):
        return (client or self.admin_c).get(reverse("engage:overview"), p)

    def make(self, direction, status, days_ago=0, **kw):
        m = WhatsAppMessage.objects.create(direction=direction, wa_id=RECIPIENT, status=status, **kw)
        WhatsAppMessage.objects.filter(pk=m.pk).update(created_at=timezone.now() - datetime.timedelta(days=days_ago))
        return m

    def test_not_connected_until_configured_with_no_numbers(self):
        r = self.get()
        for key in ("whatsapp_total", "whatsapp_sent", "whatsapp_delivered", "whatsapp_failed"):
            k = self.kpi(r, key)
            self.assertEqual((k["state"], k["value"]), ("not_connected", "\u2014"), key)
        self.assertEqual(next(c for c in r.context["charts"] if c["key"] == "whatsapp_activity")["state"], "not_connected")

    def test_members_never_get_whatsapp_numbers(self):
        self.configure()
        self.make("out", "sent", sent_at=timezone.now())
        r = self.get(self.login_staff_with("engage_view"))
        self.assertEqual(self.kpi(r, "whatsapp_total")["state"], "restricted")
        self.assertEqual(self.kpi(r, "whatsapp_total")["value"], "\u2014")

    def test_counts_come_from_real_rows(self):
        self.configure()
        now = timezone.now()
        self.make("out", "read", sent_at=now, delivered_at=now, read_at=now)
        self.make("out", "delivered", sent_at=now, delivered_at=now)
        self.make("out", "sent", sent_at=now)
        self.make("out", "failed")
        self.make("in", "received")
        self.make("out", "sent", days_ago=40, sent_at=now)                      # outside a 7-day range
        r = self.get(range="7d")
        self.assertEqual([self.kpi(r, k)["value"] for k in ("whatsapp_total", "whatsapp_sent", "whatsapp_delivered", "whatsapp_failed")],
                         ["5", "3", "2", "1"])
        self.assertTrue(all(self.kpi(r, k)["state"] == "live" for k in ("whatsapp_total", "whatsapp_sent", "whatsapp_delivered", "whatsapp_failed")))

    def test_delta_only_with_previous_period_data(self):
        self.configure()
        self.make("in", "received"); self.make("in", "received")
        self.assertIsNone(self.kpi(self.get(range="7d"), "whatsapp_total")["delta"])
        self.make("in", "received", days_ago=9)
        self.assertEqual(self.kpi(self.get(range="7d"), "whatsapp_total")["delta"]["pct"], 100)

    def test_activity_chart_uses_real_messages(self):
        self.configure()
        self.make("in", "received"); self.make("out", "sent"); self.make("in", "received", days_ago=2)
        ch = next(c for c in self.get(range="7d").context["charts"] if c["key"] == "whatsapp_activity")["chart"]
        self.assertEqual((ch["total"], len(ch["rows"])), (3, 7))
        self.assertEqual(ch["rows"][-1]["value"], 2)

    def test_connection_error_is_visible_but_history_is_still_shown(self):
        self.configure()
        self.make("in", "received")
        WhatsAppConfig.objects.update(connection_status="error", last_error="Invalid token")
        k = self.kpi(self.get(), "whatsapp_total")
        self.assertEqual((k["state"], k["value"]), ("live", "1"))
        self.assertIn("Connection error", k["note"])

    def test_a_broken_whatsapp_data_source_cannot_break_the_dashboard(self):
        self.configure()
        with mock.patch("engage.whatsapp.dashboard_providers.service.get_config", side_effect=RuntimeError("db down")):
            r = self.get()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.kpi(r, "whatsapp_total")["state"], "error")
        self.assertEqual(self.kpi(r, "contacts")["state"], "live")             # Phase 02 contacts metrics unaffected
        self.assertEqual(self.admin_c.get(reverse("dashboard")).status_code, 200)   # the CRM does not depend on WhatsApp

    def test_contact_metrics_and_other_kpis_are_unchanged(self):
        r = self.get()
        self.assertEqual(self.kpi(r, "contacts")["state"], "live")
        for key in ("email_campaigns", "emails_sent", "workflows_active", "automation_pending"):
            self.assertEqual(self.kpi(r, key)["state"], "coming_soon", key)

    def test_dashboard_query_count_does_not_depend_on_message_volume(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        self.configure()
        self.make("in", "received"); self.get()
        with CaptureQueriesContext(connection) as small:
            self.get()
        for _ in range(30):
            self.make("out", "sent", sent_at=timezone.now())
        with CaptureQueriesContext(connection) as large:
            self.get()
        self.assertEqual(len(small), len(large))


class CrmRegressionTests2(WaBase):
    def test_webhook_traffic_does_not_touch_crm_data(self):
        self.configure(connected=False)
        Contact.objects.create(name="Asha", phone="98765 43210", phone_normalized="9876543210")
        before = list(Contact.objects.values())
        self.post_hook(self.wa_payload(messages=[self.inbound()]))
        self.assertEqual(list(Contact.objects.values()), before)

    def test_crm_pages_still_work_when_whatsapp_is_misconfigured(self):
        self.configure(connected=False)
        WhatsAppConfig.objects.update(access_token_enc="garbage")
        for name in ("dashboard", "contacts"):
            self.assertEqual(self.admin_c.get(reverse(name)).status_code, 200, name)
        self.assertEqual(self.admin_c.get(reverse("engage:overview")).status_code, 200)
