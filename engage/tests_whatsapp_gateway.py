"""
Webhook fan-out tests (Meta -> Growwex gateway -> n8n). NOT YET EXECUTED under Django.
The n8n receiver is replaced by a recorder (forwarder.deliver is mocked); the byte-level behaviour of the real HTTP
forwarder against a real local server IS covered and WAS executed in engage/tests_whatsapp_forwarder.py.
"""
import datetime
import hashlib
import hmac
import json
import os
from unittest import mock

from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from .models import WhatsAppConfig, WhatsAppForwardDelivery, WhatsAppMessage, WhatsAppRawEvent
from .tests_whatsapp import APP_SECRET, RECIPIENT, WaBase, URL
from .whatsapp import forwarder, gateway, service, signature

N8N_URL = "https://n8n.example.com/webhook/abc-secret-path"
GW_TOKEN = "gw_x7Qp2LmN9vR4tYb8KdE1sWcZ6uHjA3fG"      # test value, 35 chars


class FanOutBase(WaBase):
    def setUp(self):
        super().setUp()
        self.configure(connected=False)
        env = mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": N8N_URL, "WHATSAPP_N8N_GATEWAY_TOKEN": GW_TOKEN})
        env.start(); self.addCleanup(env.stop)
        os.environ.pop("WHATSAPP_FORWARDING", None)      # fan-out tests run with forwarding ON (the default)
        self.sent, self.outcomes = [], []
        patch = mock.patch("engage.whatsapp.gateway.forwarder.deliver", side_effect=self._deliver)
        patch.start(); self.addCleanup(patch.stop)

    def _deliver(self, url, body, headers, session=None):
        self.sent.append({"url": url, "body": bytes(body), "headers": dict(headers)})
        return self.outcomes.pop(0) if self.outcomes else forwarder.Result(forwarder.DELIVERED, 200)

    def post_raw(self, raw, extra=None, secret=APP_SECRET):
        hdr = {"HTTP_X_HUB_SIGNATURE_256": "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()}
        hdr.update(extra or {})
        return Client().post(reverse(URL), data=raw, content_type="application/json", **hdr)

    def payload_bytes(self, **kw):
        return json.dumps(self.wa_payload(**kw), indent=2, ensure_ascii=False).encode()     # deliberately not compact


class BothDestinationsTests(FanOutBase):
    def test_growwex_and_n8n_both_receive_the_same_event(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.BOTH", text="Namaste \u00e9")])
        r = self.post_raw(raw)
        self.assertEqual((r.status_code, r.json()["status"], r.json()["forwarded"]), (200, "ok", True))
        # Growwex side
        self.assertEqual(WhatsAppMessage.objects.get(wamid="wamid.BOTH").body, "Namaste \u00e9")
        # n8n side: exactly one POST, to the configured URL, with the identical bytes
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["url"], N8N_URL)
        self.assertEqual(self.sent[0]["body"], raw)
        self.assertEqual(WhatsAppForwardDelivery.objects.get().status, "delivered")

    def test_original_signature_is_forwarded_and_still_valid_for_the_receiver(self):
        raw = self.payload_bytes(messages=[self.inbound()])
        self.post_raw(raw, {"HTTP_X_HUB_SIGNATURE": "sha1=legacy", "HTTP_USER_AGENT": "facebookexternalua"})
        h = self.sent[0]["headers"]
        self.assertTrue(signature.verify_signature(APP_SECRET, self.sent[0]["body"], h["X-Hub-Signature-256"]))
        self.assertEqual((h["X-Hub-Signature"], h["User-Agent"], h[forwarder.LOOP_HEADER]), ("sha1=legacy", "facebookexternalua", "1"))

    def test_body_is_never_reserialised(self):
        raw = self.payload_bytes(statuses=[self.status("wamid.S1", "delivered")])
        self.assertNotEqual(raw, json.dumps(json.loads(raw)).encode())            # proves the fixture is not already compact
        self.post_raw(raw)
        self.assertEqual(self.sent[0]["body"], raw)

    def test_ids_and_timestamps_are_preserved_on_both_sides(self):
        self.outbound(wamid="wamid.S1", status="sent")
        ts = 1700000123
        raw = self.payload_bytes(messages=[self.inbound("wamid.M1", ts=ts)], statuses=[self.status("wamid.S1", "delivered", ts=ts + 5)])
        self.post_raw(raw)
        self.assertIn(b"wamid.M1", self.sent[0]["body"]); self.assertIn(str(ts).encode(), self.sent[0]["body"])
        self.assertEqual(WhatsAppMessage.objects.get(wamid="wamid.M1").provider_at.timestamp(), ts)
        self.assertEqual(WhatsAppMessage.objects.get(wamid="wamid.S1").delivered_at.timestamp(), ts + 5)

    def test_status_events_reach_both(self):
        self.outbound(wamid="wamid.S2", status="sent")
        self.post_raw(self.payload_bytes(statuses=[self.status("wamid.S2", "read")]))
        self.assertEqual(WhatsAppMessage.objects.get(wamid="wamid.S2").status, "read")
        self.assertIn(b"wamid.S2", self.sent[0]["body"])

    def test_events_that_growwex_ignores_are_still_forwarded(self):
        raw = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "message_template_status_update", "value": {"event": "APPROVED"}}]}]}).encode()
        self.post_raw(raw)
        self.assertEqual(self.sent[0]["body"], raw)                  # n8n keeps getting everything it received before
        self.assertEqual(WhatsAppMessage.objects.count(), 0)


class IndependenceTests(FanOutBase):
    def test_n8n_outage_never_blocks_growwex(self):
        self.outcomes = [forwarder.Result(forwarder.RETRY, 503, "The receiver answered HTTP 503.")]
        r = self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.N1")]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(WhatsAppMessage.objects.filter(wamid="wamid.N1").count(), 1)
        d = WhatsAppForwardDelivery.objects.get()
        self.assertEqual((d.status, d.attempts, d.last_http_status), ("pending", 1, 503))
        self.assertGreater(d.next_attempt_at, timezone.now())

    def test_growwex_processing_failure_never_blocks_n8n(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.G1")])
        with mock.patch("engage.whatsapp.service.process_events", side_effect=RuntimeError("bug")):
            r = self.post_raw(raw)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.sent[0]["body"], raw)
        self.assertEqual(WhatsAppForwardDelivery.objects.get().status, "delivered")
        self.assertEqual(WhatsAppRawEvent.objects.get().local_status, "failed")
        gateway.dispatch_due()
        self.assertEqual(WhatsAppMessage.objects.filter(wamid="wamid.G1").count(), 1)       # recovered from the stored bytes
        self.assertEqual(len(self.sent), 1)                                                  # and n8n was not sent it twice

    def test_failure_to_store_means_nothing_is_forwarded_and_meta_retries(self):
        with mock.patch("engage.whatsapp.gateway.WhatsAppRawEvent.objects.get_or_create", side_effect=RuntimeError("db")):
            self.assertEqual(self.post_raw(self.payload_bytes(messages=[self.inbound()])).status_code, 500)
        self.assertEqual(self.sent, [])

    def test_invalid_signature_stores_and_forwards_nothing(self):
        raw = self.payload_bytes(messages=[self.inbound()])
        self.assertEqual(self.post_raw(raw, secret="wrong-secret-0123456789").status_code, 403)
        self.assertEqual(Client().post(reverse(URL), data=raw, content_type="application/json").status_code, 403)
        self.assertEqual((WhatsAppRawEvent.objects.count(), self.sent), (0, []))

    def test_missing_url_still_queues_the_event_and_growwex_behaviour_is_unchanged(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": ""}):
            r = self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.X1")]))
        self.assertEqual((r.status_code, r.json()["queued"]), (200, True))
        self.assertEqual((WhatsAppForwardDelivery.objects.get().status, self.sent), ("pending", []))
        self.assertEqual(WhatsAppMessage.objects.filter(wamid="wamid.X1").count(), 1)


class DuplicateAndLoopTests(FanOutBase):
    def test_meta_redelivery_is_acknowledged_without_double_processing_or_double_forwarding(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.D1")])
        self.assertEqual(self.post_raw(raw).json()["status"], "ok")
        self.assertEqual(self.post_raw(raw).json()["status"], "duplicate")
        self.assertEqual((WhatsAppRawEvent.objects.count(), WhatsAppForwardDelivery.objects.count(), len(self.sent)), (1, 1, 1))
        self.assertEqual(WhatsAppMessage.objects.filter(wamid="wamid.D1").count(), 1)

    def test_a_request_that_was_already_forwarded_is_processed_but_never_forwarded_again(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.L1")])
        r = self.post_raw(raw, {"HTTP_X_GROWWEX_FORWARDED": "1"})
        self.assertEqual((r.status_code, r.json()["loop_guard"], r.json()["forwarded"]), (200, True, False))
        self.assertEqual((WhatsAppForwardDelivery.objects.count(), self.sent), (0, []))
        self.assertEqual(WhatsAppMessage.objects.filter(wamid="wamid.L1").count(), 1)

    def test_a_forward_url_pointing_back_at_growwex_is_refused(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": "https://testserver" + reverse(URL)}):
            self.assertIn("loop", gateway.target_problem())
            r = self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.L2")]))
            page = self.admin_c.get(reverse("engage:whatsapp_cloud_api"))
        self.assertEqual((r.status_code, self.sent), (200, []))
        self.assertEqual(WhatsAppForwardDelivery.objects.get().status, "pending")        # queued, never lost, never sent to ourselves
        self.assertContains(page, "Forward URL rejected")

    def test_http_forward_urls_are_refused_outside_debug(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": "http://n8n.example.com/x"}), self.settings(DEBUG=False):
            self.assertNotEqual(gateway.target_problem(), "")


class RetryStrategyTests(FanOutBase):
    def setUp(self):
        super().setUp()
        self.t0 = timezone.now()
        self.outcomes = [forwarder.Result(forwarder.RETRY, 503, "x")]
        self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.R1")]))
        self.d = WhatsAppForwardDelivery.objects.get()

    def run_at(self, seconds):
        return gateway.dispatch_due(now=self.t0 + datetime.timedelta(seconds=seconds))

    def test_nothing_is_sent_before_the_backoff_elapses(self):
        before = len(self.sent)
        self.run_at(5)
        self.assertEqual(len(self.sent), before)

    def test_recovers_when_n8n_comes_back(self):
        self.run_at(3600)                                  # n8n healthy again (default outcome: delivered)
        self.d.refresh_from_db()
        self.assertEqual(self.d.status, "delivered")
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(self.sent[0]["body"], self.sent[1]["body"])
        self.assertEqual(self.sent[0]["headers"][forwarder.EVENT_HEADER], self.sent[1]["headers"][forwarder.EVENT_HEADER])

    def test_gives_up_after_the_last_attempt_and_can_be_retried_by_an_admin(self):
        self.outcomes = [forwarder.Result(forwarder.RETRY, 503, "x")] * 40
        t = 0
        for _ in range(forwarder.MAX_ATTEMPTS + 3):
            t += 100000
            self.run_at(t)
        self.d.refresh_from_db()
        self.assertEqual((self.d.status, self.d.attempts), ("failed", forwarder.MAX_ATTEMPTS))
        n = len(self.sent)
        self.run_at(t + 10 ** 7)
        self.assertEqual(len(self.sent), n)                # no more automatic attempts
        self.outcomes = []                                 # n8n is healthy again
        r = self.admin_c.post(reverse("engage:whatsapp_forward_retry"), follow=True)
        self.d.refresh_from_db()
        self.assertContains(r, "queued for another attempt")
        self.assertEqual(self.d.status, "delivered")       # retried immediately (mock now answers delivered)

    def test_unconfirmed_is_never_resent_automatically(self):
        WhatsAppForwardDelivery.objects.update(status="pending", attempts=0, next_attempt_at=self.t0)
        self.outcomes = [forwarder.Result(forwarder.UNCONFIRMED, None, "no answer")]
        self.run_at(1)
        n = len(self.sent)
        self.run_at(10 ** 7)
        self.d.refresh_from_db()
        self.assertEqual((self.d.status, len(self.sent)), ("unconfirmed", n))

    def test_a_claimed_delivery_is_not_sent_twice_by_a_concurrent_worker(self):
        WhatsAppForwardDelivery.objects.update(status="pending", attempts=0, next_attempt_at=self.t0)
        now = self.t0 + datetime.timedelta(seconds=1)
        WhatsAppForwardDelivery.objects.update(next_attempt_at=now + gateway.LEASE)       # another worker holds the lease
        n = len(self.sent)
        gateway.dispatch_due(now=now)
        self.assertEqual(len(self.sent), n)

    def test_management_command_drains_the_outbox(self):
        from io import StringIO
        out = StringIO()
        with mock.patch.object(gateway, "dispatch_due", return_value={"delivered": 1}) as m:
            call_command("deliver_whatsapp_forwards", stdout=out)
        m.assert_called_once()
        self.assertIn("delivered", out.getvalue())


class AdminSurfaceAndRetentionTests(FanOutBase):
    def test_forward_url_is_never_shown_only_the_host(self):
        self.post_raw(self.payload_bytes(messages=[self.inbound()]))
        html = self.admin_c.get(reverse("engage:whatsapp_cloud_api")).content.decode()
        self.assertNotIn("abc-secret-path", html)
        self.assertIn("n8n.example.com", html)
        self.assertIn("Forwarding to n8n", html)

    def test_retry_endpoint_is_admin_only(self):
        url = reverse("engage:whatsapp_forward_retry")
        self.assertEqual(self.login_staff_with("engage_view").post(url).status_code, 403)
        self.assertEqual(Client().post(url).status_code, 302)
        self.assertEqual(self.admin_c.get(url).status_code, 405)

    def test_prune_removes_only_resolved_events_and_keeps_unresolved_deliveries_inspectable(self):
        old = timezone.now() - datetime.timedelta(days=gateway.retention_days() + 1)

        def ev(tag, local="done", delivery=None):
            e = WhatsAppRawEvent.objects.create(body=tag.encode(), body_sha256=hashlib.sha256(tag.encode()).hexdigest(), local_status=local)
            WhatsAppRawEvent.objects.filter(pk=e.pk).update(received_at=old)
            if delivery:
                WhatsAppForwardDelivery.objects.create(event=e, target="n8n", status=delivery, next_attempt_at=timezone.now())
            return e
        gone = [ev("delivered", delivery="delivered"), ev("nodelivery"), ev("discarded", delivery="discarded"), ev("skipped", delivery="skipped")]
        kept = [ev("local-failed", local="failed"), ev("pending", delivery="pending"), ev("failed", delivery="failed"), ev("unconfirmed", delivery="unconfirmed")]
        fresh = WhatsAppRawEvent.objects.create(body=b"d", body_sha256="d" * 64, local_status="done")
        gateway.prune()
        self.assertEqual(set(WhatsAppRawEvent.objects.values_list("pk", flat=True)), {e.pk for e in kept} | {fresh.pk})

    def test_forwarding_does_not_change_phase_three_connection_or_secret_handling(self):
        self.post_raw(self.payload_bytes(messages=[self.inbound()]))
        html = self.admin_c.get(reverse("engage:whatsapp_cloud_api")).content.decode()
        for secret in ("appsecret_0123456789abcdef", "EAAGlongLivedAccessToken0123456789", "abc-secret-path"):
            self.assertNotIn(secret, html)


# ===================================================================== Rev 3 regression tests
class OutboxNeverLosesEventsTests(FanOutBase):
    """The confirmed risk: an authentic event arriving while the n8n URL is missing or invalid must stay queued for n8n."""
    def setUp(self):
        super().setUp()
        os.environ.pop("WHATSAPP_N8N_FORWARD_URL", None)      # start every test with forwarding NOT configured

    def with_url(self, url=N8N_URL):
        return mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": url})

    def test_full_scenario_event_without_url_then_duplicate_then_url_then_delivery(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.SCN1", text="Namaste \u00e9")])
        # 1-2: authentic event arrives with NO forwarding URL: raw event AND outbox row are both stored
        r = self.post_raw(raw, {"HTTP_USER_AGENT": "facebookexternalua"})
        self.assertEqual((r.status_code, r.json()["status"]), (200, "ok"))
        self.assertEqual((WhatsAppRawEvent.objects.count(), WhatsAppForwardDelivery.objects.count()), (1, 1))
        d = WhatsAppForwardDelivery.objects.get()
        self.assertEqual((d.status, d.attempts, d.delivered_at), ("pending", 0, None))
        self.assertEqual(self.sent, [])
        self.assertEqual(WhatsAppMessage.objects.filter(wamid="wamid.SCN1").count(), 1)       # Growwex itself was not affected
        # 3-4: Meta delivers the identical event again: acknowledged, no second outbox row
        r2 = self.post_raw(raw)
        self.assertEqual(r2.json()["status"], "duplicate")
        self.assertEqual((WhatsAppRawEvent.objects.count(), WhatsAppForwardDelivery.objects.count()), (1, 1))
        # the dispatcher with still no URL changes nothing: not delivered, no attempt consumed
        gateway.dispatch_due()
        d.refresh_from_db()
        self.assertEqual((d.status, d.attempts, self.sent), ("pending", 0, []))
        # 5-6: the URL is configured later and the scheduled dispatcher forwards the OLD queued event
        with self.with_url():
            summary = gateway.dispatch_due()
        d.refresh_from_db()
        self.assertEqual((summary["delivered"], d.status, d.attempts), (1, "delivered", 1))
        # 7: byte-identical body and the original signature
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["body"], raw)
        self.assertEqual(self.sent[0]["headers"]["X-Hub-Signature-256"], "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest())
        self.assertTrue(signature.verify_signature(APP_SECRET, self.sent[0]["body"], self.sent[0]["headers"]["X-Hub-Signature-256"]))
        self.assertEqual(self.sent[0]["headers"]["User-Agent"], "facebookexternalua")
        # a further Meta retry after delivery still creates nothing and re-sends nothing
        with self.with_url():
            self.assertEqual(self.post_raw(raw).json()["status"], "duplicate")
        self.assertEqual((WhatsAppForwardDelivery.objects.count(), len(self.sent)), (1, 1))

    def test_loop_protected_forwarded_events_are_not_forwarded_again(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.LOOP1")])
        with self.with_url():
            r = self.post_raw(raw, {"HTTP_X_GROWWEX_FORWARDED": "1"})
            gateway.dispatch_due()
        self.assertEqual((r.json()["queued"], r.json()["loop_guard"]), (False, True))
        self.assertEqual((WhatsAppForwardDelivery.objects.count(), self.sent), (0, []))
        gateway.dispatch_due()                                      # the repair pass must not resurrect a looped event either
        self.assertEqual((WhatsAppForwardDelivery.objects.count(), self.sent), (0, []))
        # the authentic copy straight from Meta arrives later: it IS forwarded, exactly once
        with self.with_url():
            self.assertEqual(self.post_raw(raw).json()["status"], "duplicate")
            self.post_raw(raw)
            gateway.dispatch_due()
        self.assertEqual((WhatsAppForwardDelivery.objects.count(), len(self.sent)), (1, 1))

    def test_invalid_target_urls_never_cause_silent_event_loss(self):
        bad_urls = ["http://n8n.example.com/webhook/x", "https://user:pw@n8n.example.com/x", "ftp://n8n.example.com/x",
                    "not a url", "https://testserver" + reverse(URL)]
        raws = []
        with self.settings(DEBUG=False):
            for i, bad in enumerate(bad_urls):
                raw = self.payload_bytes(messages=[self.inbound(f"wamid.BAD{i}")])
                raws.append(raw)
                with self.with_url(bad):
                    self.assertNotEqual(gateway.target_problem(), "")
                    self.assertEqual(self.post_raw(raw).status_code, 200)
                    gateway.dispatch_due()
            self.assertEqual(self.sent, [])                                                     # nothing sent anywhere
            self.assertEqual(list(WhatsAppForwardDelivery.objects.values_list("status", "attempts")), [("pending", 0)] * len(bad_urls))
            with self.with_url():                                                               # URL fixed
                gateway.dispatch_due(limit=50)
        self.assertEqual(sorted(x["body"] for x in self.sent), sorted(raws))                    # every event delivered, once, intact
        self.assertEqual(set(WhatsAppForwardDelivery.objects.values_list("status", flat=True)), {"delivered"})

    def test_queued_event_keeps_its_retry_state_across_a_config_outage(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.KEEP")])
        self.outcomes = [forwarder.Result(forwarder.RETRY, 503, "x")]
        with self.with_url():
            self.post_raw(raw)                                       # first attempt fails, backing off
        d = WhatsAppForwardDelivery.objects.get()
        before = (d.status, d.attempts, d.next_attempt_at)
        gateway.dispatch_due(now=timezone.now() + datetime.timedelta(days=1))      # URL now missing
        d.refresh_from_db()
        self.assertEqual((d.status, d.attempts, d.next_attempt_at), before)
        with self.with_url():
            gateway.dispatch_due(now=timezone.now() + datetime.timedelta(days=1))
        d.refresh_from_db()
        self.assertEqual((d.status, d.attempts), ("delivered", 2))

    def test_event_stored_without_an_outbox_row_is_repaired(self):
        raw = self.payload_bytes(messages=[self.inbound("wamid.OLD")])
        ev = WhatsAppRawEvent.objects.create(body=raw, body_sha256=hashlib.sha256(raw).hexdigest(), signature_256="sha256=abc", local_status="done")
        with self.with_url():
            self.assertEqual(gateway.dispatch_due()["backfilled"], 1)       # repair pass (e.g. stored by an earlier build)
        self.assertEqual((WhatsAppForwardDelivery.objects.get(event=ev).status, self.sent[0]["body"]), ("delivered", raw))
        raw2 = self.payload_bytes(messages=[self.inbound("wamid.OLD2")])
        ev2 = WhatsAppRawEvent.objects.create(body=raw2, body_sha256=hashlib.sha256(raw2).hexdigest(), local_status="done")
        self.assertEqual(self.post_raw(raw2).json()["status"], "duplicate")        # a Meta retry also repairs it
        self.assertEqual(WhatsAppForwardDelivery.objects.filter(event=ev2).count(), 1)

    def test_unique_event_target_constraint_is_kept(self):
        from django.db import IntegrityError, transaction
        self.post_raw(self.payload_bytes(messages=[self.inbound()]))
        ev = WhatsAppRawEvent.objects.get()
        with self.assertRaises(IntegrityError), transaction.atomic():
            WhatsAppForwardDelivery.objects.create(event=ev, target="n8n", next_attempt_at=timezone.now())

    def test_raw_event_and_outbox_row_are_created_in_one_transaction(self):
        with mock.patch("engage.whatsapp.gateway.WhatsAppForwardDelivery.objects.get_or_create", side_effect=RuntimeError("db")):
            self.assertEqual(self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.TX")])).status_code, 500)
        self.assertEqual((WhatsAppRawEvent.objects.count(), WhatsAppForwardDelivery.objects.count()), (0, 0))   # nothing half-stored
        self.assertEqual(self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.TX")])).status_code, 200)   # Meta's retry
        self.assertEqual((WhatsAppRawEvent.objects.count(), WhatsAppForwardDelivery.objects.count()), (1, 1))

    def test_explicit_off_records_skipped_rows_and_never_resurrects_them(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_FORWARDING": "off"}):
            r = self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.OFF")]))
        self.assertEqual(r.json()["queued"], False)
        self.assertEqual(WhatsAppForwardDelivery.objects.get().status, "skipped")
        with self.with_url():                                                   # forwarding switched on later
            gateway.dispatch_due()
        self.assertEqual(self.sent, [])                                         # events received while off are not re-sent

    def test_failed_and_unconfirmed_remain_inspectable(self):
        for tag, st in (("f", "failed"), ("u", "unconfirmed")):
            e = WhatsAppRawEvent.objects.create(body=tag.encode(), body_sha256=tag * 64, local_status="done")
            WhatsAppRawEvent.objects.filter(pk=e.pk).update(received_at=timezone.now() - datetime.timedelta(days=60))
            WhatsAppForwardDelivery.objects.create(event=e, target="n8n", status=st, attempts=3, last_http_status=502, last_error="boom", next_attempt_at=timezone.now())
        gateway.prune()
        self.assertEqual(WhatsAppForwardDelivery.objects.count(), 2)
        html = self.admin_c.get(reverse("engage:whatsapp_cloud_api")).content.decode()
        self.assertIn("Failed and unconfirmed deliveries", html)
        self.assertIn("boom", html)
        self.assertIn("502", html)


class WaitingStateAndVerificationSafetyTests(FanOutBase):
    def setUp(self):
        super().setUp()
        os.environ.pop("WHATSAPP_N8N_FORWARD_URL", None)

    def handshake(self):
        from .tests_whatsapp import VERIFY
        return Client().get(reverse(URL), {"hub.mode": "subscribe", "hub.verify_token": VERIFY, "hub.challenge": "777"})

    def test_ui_shows_waiting_state_and_queued_count_without_claiming_delivery(self):
        self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.UI1")]))
        r = self.admin_c.get(reverse("engage:whatsapp_cloud_api"))
        self.assertContains(r, "Waiting for n8n forwarding configuration")
        self.assertContains(r, "1 event(s) are queued for n8n")
        self.assertContains(r, "not marked delivered")
        self.assertContains(r, "verification is currently refused")
        self.assertEqual(r.context["fwd"]["delivered"], 0)

    def test_ui_switches_to_active_and_ready_when_configured(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": N8N_URL}):
            r = self.admin_c.get(reverse("engage:whatsapp_cloud_api"))
        self.assertEqual((r.context["fwd"]["state"], r.context["fwd"]["readiness"]["ready"]), ("active", True))
        self.assertContains(r, "Ready for cutover")
        self.assertNotContains(r, "abc-secret-path")

    def test_first_verification_is_refused_while_forwarding_is_not_configured(self):
        r = self.handshake()
        self.assertEqual(r.status_code, 403)
        self.assertIn("WHATSAPP_N8N_FORWARD_URL", r.content.decode())
        self.assertIn("Nothing was changed", r.content.decode())
        self.assertIsNone(WhatsAppConfig.objects.get().webhook_verified_at)

    def test_first_verification_is_refused_for_an_invalid_url(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": "https://testserver" + reverse(URL)}):
            r = self.handshake()
        self.assertEqual(r.status_code, 403)
        self.assertIn("rejected", r.content.decode())
        self.assertIsNone(WhatsAppConfig.objects.get().webhook_verified_at)

    def test_first_verification_is_refused_without_the_app_secret(self):
        WhatsAppConfig.objects.update(app_secret_enc="", app_secret_last4="")
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": N8N_URL}):
            r = self.handshake()
        self.assertEqual(r.status_code, 403)
        self.assertIn("App Secret", r.content.decode())

    def test_verification_succeeds_when_forwarding_is_configured(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": N8N_URL}):
            r = self.handshake()
        self.assertEqual((r.status_code, r.content), (200, b"777"))
        self.assertIsNotNone(WhatsAppConfig.objects.get().webhook_verified_at)

    def test_verification_succeeds_when_forwarding_is_explicitly_off(self):
        with mock.patch.dict(os.environ, {"WHATSAPP_FORWARDING": "off"}):
            self.assertEqual(self.handshake().status_code, 200)

    def test_an_active_webhook_can_reverify_while_config_is_temporarily_missing_and_events_stay_queued(self):
        stamp = timezone.now() - datetime.timedelta(days=1)
        WhatsAppConfig.objects.update(webhook_verified_at=stamp)          # already cut over earlier
        r = self.handshake()                                              # URL is missing right now
        self.assertEqual((r.status_code, r.content), (200, b"777"))
        self.assertEqual(WhatsAppConfig.objects.get().webhook_verified_at, stamp)       # not re-stamped as "ready"
        raw = self.payload_bytes(messages=[self.inbound("wamid.TEMP")])
        self.assertEqual(self.post_raw(raw).status_code, 200)             # events are still accepted...
        self.assertEqual(WhatsAppForwardDelivery.objects.get().status, "pending")      # ...and durably queued, never discarded
        with mock.patch.dict(os.environ, {"WHATSAPP_N8N_FORWARD_URL": N8N_URL}):
            gateway.dispatch_due()
        self.assertEqual(self.sent[0]["body"], raw)

    def test_wrong_token_is_still_refused_first(self):
        r = Client().get(reverse(URL), {"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "1"})
        self.assertEqual(r.status_code, 403)
        self.assertNotIn("WHATSAPP_N8N_FORWARD_URL", r.content.decode())     # no configuration hints to unauthenticated callers

    def test_dispatch_endpoint_refuses_without_a_valid_url_and_keeps_events(self):
        self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.DSP")]))
        r = self.admin_c.post(reverse("engage:whatsapp_forward_dispatch"), follow=True)
        self.assertContains(r, "Waiting events are kept")
        self.assertEqual((WhatsAppForwardDelivery.objects.get().status, self.sent), ("pending", []))

    def test_discard_needs_explicit_confirmation_and_is_audited(self):
        from crm.models import AuditLog
        self.post_raw(self.payload_bytes(messages=[self.inbound("wamid.DSC")]))
        self.admin_c.post(reverse("engage:whatsapp_forward_discard"), {"confirm": "yes"})
        self.assertEqual(WhatsAppForwardDelivery.objects.get().status, "pending")
        self.admin_c.post(reverse("engage:whatsapp_forward_discard"), {"confirm": "DISCARD"})
        self.assertEqual(WhatsAppForwardDelivery.objects.get().status, "discarded")
        self.assertTrue(AuditLog.objects.filter(action="engage_whatsapp_forwarding").exists())

    def test_new_endpoints_are_admin_only(self):
        for name in ("whatsapp_forward_dispatch", "whatsapp_forward_discard"):
            self.assertEqual(self.login_staff_with("engage_view").post(reverse(f"engage:{name}")).status_code, 403, name)
            self.assertEqual(Client().post(reverse(f"engage:{name}")).status_code, 302, name)


class LedgerPruneTests(FanOutBase):
    def test_idempotency_ledger_does_not_grow_forever_but_keeps_the_dedupe_window(self):
        from .models import WhatsAppWebhookEvent
        old = timezone.now() - datetime.timedelta(days=gateway.ledger_days() + 1)
        a = WhatsAppWebhookEvent.objects.create(dedupe_key="status:old:sent", kind="status", wamid="old", applied=False)    # parked, never matched
        b = WhatsAppWebhookEvent.objects.create(dedupe_key="msg:old", kind="message", wamid="old", applied=True)
        c = WhatsAppWebhookEvent.objects.create(dedupe_key="msg:new", kind="message", wamid="new", applied=True)
        WhatsAppWebhookEvent.objects.filter(pk__in=[a.pk, b.pk]).update(created_at=old)
        gateway.prune()
        self.assertEqual(list(WhatsAppWebhookEvent.objects.values_list("pk", flat=True)), [c.pk])
