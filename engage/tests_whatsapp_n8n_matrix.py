"""
n8n compatibility matrix with MOCKED payloads (Meta -> Growwex gateway -> n8n stand-in). NOT YET EXECUTED under Django.
No real WhatsApp message is sent, no real n8n workflow is contacted or modified: the n8n side is a recorder
(forwarder.deliver is mocked). The real-HTTP byte-level behaviour is covered by engage/tests_whatsapp_forwarder.py (executed).
What the real n8n workflow does with these events could NOT be checked: its JSON export was not available to me.
"""
import hashlib
import hmac
import json
import os
from unittest import mock

from django.test import Client
from django.urls import reverse

from crm.models import AuditLog

from .models import WhatsAppForwardDelivery, WhatsAppMessage, WhatsAppRawEvent
from .tests_whatsapp import APP_SECRET, RECIPIENT, VERIFY, URL
from .tests_whatsapp_gateway import FanOutBase, GW_TOKEN, N8N_URL
from .whatsapp import forwarder, gateway, signature


class Matrix(FanOutBase):
    def last_forward(self):
        return self.sent[-1]

    def assert_reaches_both(self, raw):
        """Growwex got a 200, n8n's stand-in received the identical bytes + original signature + gateway token."""
        f = self.last_forward()
        self.assertEqual(f["url"], N8N_URL)
        self.assertEqual(f["body"], raw)
        self.assertTrue(signature.verify_signature(APP_SECRET, f["body"], f["headers"]["X-Hub-Signature-256"]))
        self.assertEqual(f["headers"][forwarder.GATEWAY_HEADER], GW_TOKEN)


class VerificationAndMessages(Matrix):
    def test_get_verification_is_answered_by_growwex_and_never_reaches_n8n(self):
        r = Client().get(reverse(URL), {"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "424242"})
        self.assertEqual((r.status_code, r.content), (200, b"424242"))
        self.assertEqual(self.sent, [])

    def test_incoming_message(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.MSG1", text="Hello")])
        self.assertEqual(self.post_raw(raw).status_code, 200)
        self.assertEqual(WhatsAppMessage.objects.get(wamid="wamid.MSG1").body, "Hello")
        self.assert_reaches_both(raw)


class StatusEvents(Matrix):
    def test_each_status_is_applied_by_growwex_and_forwarded_unchanged(self):
        for i, st in enumerate(("sent", "delivered", "read", "failed")):
            with self.subTest(status=st):
                wamid = f"wamid.ST{i}"
                self.outbound(wamid=wamid, status="queued")
                extra = {"errors": [{"code": 131026, "title": "Message undeliverable"}]} if st == "failed" else {}
                raw = self.payload_bytes(statuses=[self.status(wamid, st, **extra)])
                self.assertEqual(self.post_raw(raw).status_code, 200)
                self.assertEqual(WhatsAppMessage.objects.get(wamid=wamid).status, st)
                self.assert_reaches_both(raw)
                self.assertIn(st.encode(), self.last_forward()["body"])

    def test_one_payload_with_messages_and_statuses_is_processed_by_both(self):
        self.outbound(wamid="wamid.BOTH_S", status="sent")
        raw = self.payload_bytes(messages=[self.inbound("wamid.BOTH_M", text="Reply")], statuses=[self.status("wamid.BOTH_S", "delivered")])
        before = len(self.sent)
        self.assertEqual(self.post_raw(raw).status_code, 200)
        self.assertEqual(WhatsAppMessage.objects.get(wamid="wamid.BOTH_M").body, "Reply")          # Growwex: the message...
        self.assertEqual(WhatsAppMessage.objects.get(wamid="wamid.BOTH_S").status, "delivered")    # ...and the status
        self.assertEqual(len(self.sent) - before, 1)                                               # n8n: ONE request carrying both
        body = json.loads(self.last_forward()["body"])
        value = body["entry"][0]["changes"][0]["value"]
        self.assertTrue(value["messages"] and value["statuses"])                                    # nothing split or dropped
        self.assert_reaches_both(raw)


class DuplicatesRetriesAndAuth(Matrix):
    def test_duplicate_delivery_is_idempotent_in_growwex_and_not_resent_to_n8n(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.DUP")])
        self.assertEqual(self.post_raw(raw).json()["status"], "ok")
        self.assertEqual(self.post_raw(raw).json()["status"], "duplicate")
        self.assertEqual((WhatsAppMessage.objects.filter(wamid="wamid.DUP").count(), len(self.sent), WhatsAppForwardDelivery.objects.count()), (1, 1, 1))

    def test_forwarding_retry_after_an_n8n_error_delivers_the_same_bytes_later(self):
        self.outcomes = [forwarder.Result(forwarder.RETRY, 503, "x")]
        raw = self.payload_bytes(messages=[self.inbound("wamid.RT")])
        self.post_raw(raw)
        self.assertEqual(WhatsAppForwardDelivery.objects.get().status, "pending")
        from datetime import timedelta
        from django.utils import timezone
        gateway.dispatch_due(now=timezone.now() + timedelta(minutes=5))
        self.assertEqual(WhatsAppForwardDelivery.objects.get().status, "delivered")
        self.assertEqual(self.sent[0]["body"], self.sent[1]["body"])
        self.assert_reaches_both(raw)

    def test_n8n_rejecting_the_gateway_token_is_a_retryable_failure_not_a_silent_loss(self):
        self.outcomes = [forwarder.Result(forwarder.RETRY, 403, "The receiver answered HTTP 403.")]
        self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.AUTH")]))
        d = WhatsAppForwardDelivery.objects.get()
        self.assertEqual((d.status, d.last_http_status), ("pending", 403))
        self.assertEqual(WhatsAppMessage.objects.filter(wamid="wamid.AUTH").count(), 1)

    def test_invalid_meta_signature_reaches_neither_destination(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.BADSIG")])
        for r in (self.post_raw(raw, secret="not-the-app-secret-0123456789"),
                  Client().post(reverse(URL), data=raw, content_type="application/json"),
                  Client().post(reverse(URL), data=raw, content_type="application/json", HTTP_X_HUB_SIGNATURE_256="sha256=" + "0" * 64)):
            self.assertEqual(r.status_code, 403)
        self.assertEqual((self.sent, WhatsAppRawEvent.objects.count(), WhatsAppMessage.objects.count()), ([], 0, 0))

    def test_a_request_with_only_the_gateway_token_and_no_valid_meta_signature_is_still_rejected(self):
        raw = self.payload_bytes(messages=[self.inbound()])
        r = Client().post(reverse(URL), data=raw, content_type="application/json", HTTP_X_GROWWEX_GATEWAY_TOKEN=GW_TOKEN)
        self.assertEqual(r.status_code, 403)                    # the token authenticates Growwex TO n8n; it is not an ingress credential

    def test_gateway_token_is_sent_on_every_forward_and_follows_rotation(self):
        self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.T1")]))
        self.assertEqual(self.sent[-1]["headers"][forwarder.GATEWAY_HEADER], GW_TOKEN)
        new = "rotated_" + "Zk3Qw8Lp5Vn1Xt6Rb9Cd2Ym7Hs4Ja0Fe"
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_GATEWAY_TOKEN": new}):
            self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.T2")]))
        self.assertEqual(self.sent[-1]["headers"][forwarder.GATEWAY_HEADER], new)

    def test_nothing_is_sent_to_n8n_without_a_valid_gateway_token_but_events_stay_queued(self):
        for bad in ("", "short"):
            with mock.patch.dict(os.environ, {"WHATSAPP_N8N_GATEWAY_TOKEN": bad}):
                raw = self.payload_bytes(messages=[self.inbound(f"wamid.NT{len(bad)}")])
                self.assertEqual(self.post_raw(raw).status_code, 200)
                gateway.dispatch_due()
        self.assertEqual(self.sent, [])
        self.assertEqual(set(WhatsAppForwardDelivery.objects.values_list("status", flat=True)), {"pending"})
        gateway.dispatch_due()                                        # token valid again (outer env)
        self.assertEqual(len(self.sent), 2)

    def test_cutover_is_refused_without_a_gateway_token(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_GATEWAY_TOKEN": ""}):
            r = Client().get(reverse(URL), {"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "1"})
        self.assertEqual(r.status_code, 403)
        self.assertIn("WHATSAPP_N8N_GATEWAY_TOKEN", r.content.decode())

    def test_the_gateway_token_never_leaks(self):
        self.outcomes = [forwarder.Result(forwarder.RETRY, 500, f"boom {GW_TOKEN}")]          # even if an error text were to contain it
        with self.assertLogs("engage.whatsapp", level="DEBUG") as logs:
            import logging
            logging.getLogger("engage.whatsapp").info("sentinel")
            self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.LK")]))
        self.assertNotIn(GW_TOKEN, "\n".join(logs.output))
        self.assertNotIn(GW_TOKEN, WhatsAppForwardDelivery.objects.get().last_error)
        html = self.admin_c.get(reverse("engage:whatsapp_cloud_api")).content.decode()
        self.assertNotIn(GW_TOKEN, html)
        self.assertIn("Configured (value never shown)", html)
        self.assertNotIn(GW_TOKEN, json.dumps(list(AuditLog.objects.values("summary", "details"))))
        self.assertNotIn(GW_TOKEN, self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.LK2")])).content.decode())


class Diagnostics(Matrix):
    def test_pending_delivered_failed_and_unconfirmed_are_all_visible(self):
        self.outcomes = [forwarder.Result(forwarder.DELIVERED, 200), forwarder.Result(forwarder.RETRY, 502, "x"),
                         forwarder.Result(forwarder.UNCONFIRMED, None, "no answer")]
        for i in range(3):
            self.post_raw(self.payload_bytes(messages=[self.inbound(f"wamid.DG{i}")]))
        for st in ("failed",):
            e = WhatsAppRawEvent.objects.create(body=b"z", body_sha256="z" * 64, local_status="done")
            WhatsAppForwardDelivery.objects.create(event=e, target="n8n", status=st, next_attempt_at=__import__("django").utils.timezone.now())
        stats = self.admin_c.get(reverse("engage:whatsapp_cloud_api")).context["fwd"]
        self.assertEqual((stats["delivered"], stats["pending"], stats["unconfirmed"], stats["failed"]), (1, 1, 1, 1))

    def test_dispatcher_heartbeat_and_stale_warning(self):
        os.environ.pop("WHATSAPP_N8N_FORWARD_URL")
        self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.HB")]))        # queued, no URL
        page = self.admin_c.get(reverse("engage:whatsapp_cloud_api"))
        self.assertContains(page, "No dispatcher run in the last 10 minutes")
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": N8N_URL}):
            gateway.dispatch_due()
            page = self.admin_c.get(reverse("engage:whatsapp_cloud_api"))
        self.assertNotContains(page, "No dispatcher run in the last 10 minutes")
        self.assertIsNotNone(gateway.last_heartbeat())
