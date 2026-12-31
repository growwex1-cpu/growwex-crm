"""
Django-free tests for the webhook fan-out forwarder. They run against a REAL local HTTP server that stands in for n8n,
so they prove what actually goes over the wire: byte-identical body, original signature, loop marker, outcomes.
No network beyond 127.0.0.1, no Meta, no real n8n.       python -m unittest engage.tests_whatsapp_forwarder -v
"""
import hashlib
import hmac
import json
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from engage.whatsapp import forwarder, parser, signature

SECRET = "appsecret_0123456789abcdef"


def sign(body, secret=SECRET):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class FakeN8n:
    """Local receiver. mode: 'ok' | int status | 'slow' | 'redirect'."""
    def __init__(self, mode="ok"):
        self.mode, self.requests = mode, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                outer.requests.append({"body": body, "headers": {k.lower(): v for k, v in self.headers.items()}, "path": self.path})
                if outer.mode == "slow":
                    time.sleep(1.0)
                code = outer.mode if isinstance(outer.mode, int) else (302 if outer.mode == "redirect" else 200)
                self.send_response(code)
                if outer.mode == "redirect":
                    self.send_header("Location", f"http://127.0.0.1:{outer.port}/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/webhook/whatsapp-events"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown(); self.server.server_close()


# a payload with awkward-but-valid formatting: spacing, key order and unicode must survive untouched
RAW = ('{"object": "whatsapp_business_account",  "entry":[{"id":"999","changes":[{"field":"messages","value":'
       '{"messaging_product":"whatsapp","metadata":{"display_phone_number":"919800000000","phone_number_id":"111222333"},'
       '"messages":[{"from":"919876543210","id":"wamid.IN1","timestamp":"1700000000","type":"text","text":{"body":"Namaste \u00e9\u0928"}}],'
       '"statuses":[{"id":"wamid.OUT1","status":"delivered","timestamp":"1700000099","recipient_id":"919876543210"}]}}]}]}').encode("utf-8")
ORIGINAL = {"signature_256": sign(RAW), "signature_sha1": "sha1=abc123", "content_type": "application/json", "user_agent": "facebookexternalua"}


class FanOutOnTheWireTests(unittest.TestCase):
    def setUp(self):
        self.n8n = FakeN8n()
        self.addCleanup(self.n8n.close)

    def send(self, raw=RAW, original=ORIGINAL):
        return forwarder.deliver(self.n8n.url, raw, forwarder.forward_headers(original, "evt-1"))

    def test_receiver_gets_identical_bytes_and_a_signature_that_still_verifies(self):
        r = self.send()
        self.assertEqual(r.outcome, forwarder.DELIVERED)
        got = self.n8n.requests[0]
        self.assertEqual(got["body"], RAW)                                           # byte-identical
        self.assertEqual(got["headers"]["x-hub-signature-256"], ORIGINAL["signature_256"])
        self.assertTrue(signature.verify_signature(SECRET, got["body"], got["headers"]["x-hub-signature-256"]))   # n8n-side check

    def test_reserialising_would_have_broken_the_signature(self):
        """Why the body is forwarded as raw bytes: json round-tripping changes bytes, so the signature would fail."""
        reserialised = json.dumps(json.loads(RAW)).encode()
        self.assertNotEqual(reserialised, RAW)
        self.assertFalse(signature.verify_signature(SECRET, reserialised, ORIGINAL["signature_256"]))

    def test_original_headers_and_loop_marker(self):
        self.send()
        h = self.n8n.requests[0]["headers"]
        self.assertEqual((h["content-type"], h["x-hub-signature"], h["user-agent"]), ("application/json", "sha1=abc123", "facebookexternalua"))
        self.assertEqual((h[forwarder.LOOP_HEADER.lower()], h[forwarder.EVENT_HEADER.lower()]), ("1", "evt-1"))

    def test_missing_optional_headers_are_not_invented(self):
        forwarder.deliver(self.n8n.url, RAW, forwarder.forward_headers({"signature_256": ORIGINAL["signature_256"]}, "e"))
        h = self.n8n.requests[0]["headers"]
        self.assertNotIn("x-hub-signature", h)

    def test_both_destinations_see_the_same_events_ids_and_timestamps(self):
        """Growwex parses the raw bytes it received; the n8n stand-in parses the bytes it received: identical events."""
        self.send()
        growwex_side = parser.parse_payload(json.loads(RAW), "111222333")
        n8n_side = parser.parse_payload(json.loads(self.n8n.requests[0]["body"]), "111222333")
        self.assertEqual(growwex_side, n8n_side)
        self.assertEqual([(e["kind"], e["wamid"]) for e in growwex_side], [("message", "wamid.IN1"), ("status", "wamid.OUT1")])
        self.assertEqual(growwex_side[0]["timestamp"].timestamp(), 1700000000)           # original timestamps preserved
        self.assertEqual(growwex_side[0]["text"], "Namaste \u00e9\u0928")

    def test_2xx_is_delivered(self):
        for code in (200, 201, 202, 204):
            self.n8n.mode = code
            self.assertEqual(self.send().outcome, forwarder.DELIVERED, code)

    def test_non_2xx_is_retried_including_inactive_workflow_404(self):
        for code in (400, 401, 404, 429, 500, 502, 503):
            self.n8n.mode = code
            r = self.send()
            self.assertEqual((r.outcome, r.http_status), (forwarder.RETRY, code), code)

    def test_redirects_are_not_followed(self):
        self.n8n.mode = "redirect"
        r = self.send()
        self.assertEqual((r.outcome, r.http_status), (forwarder.RETRY, 302))
        self.assertEqual(len(self.n8n.requests), 1)

    def test_unreachable_receiver_is_retried(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()      # a port nobody listens on
        r = forwarder.deliver(f"http://127.0.0.1:{port}/x", RAW, forwarder.forward_headers(ORIGINAL, "e"))
        self.assertEqual(r.outcome, forwarder.RETRY)
        self.assertIsNone(r.http_status)

    def test_slow_receiver_is_unconfirmed_and_not_resent(self):
        self.n8n.mode = "slow"
        with mock.patch.object(forwarder, "READ_TIMEOUT", 0.2):
            r = self.send()
        self.assertEqual(r.outcome, forwarder.UNCONFIRMED)
        time.sleep(1.2)
        self.assertEqual(len(self.n8n.requests), 1)             # one request only: no automatic duplicate

    def test_deliver_never_raises_and_hides_nothing_sensitive(self):
        r = forwarder.deliver("http://127.0.0.1:1/x", RAW, forwarder.forward_headers(ORIGINAL, "e"))
        self.assertNotIn(SECRET, r.error)


TOKEN = "gw_" + "x7Qp2LmN9vR4tYb8KdE1sWcZ6uHjA3fG"       # 35 chars: a plausible gateway token (test value)


class GatewayAuthenticationOnTheWireTests(unittest.TestCase):
    def setUp(self):
        self.n8n = FakeN8n()
        self.addCleanup(self.n8n.close)

    def send(self, token=TOKEN):
        return forwarder.deliver(self.n8n.url, RAW, forwarder.forward_headers(ORIGINAL, "evt-9", token))

    def test_gateway_token_is_sent_alongside_the_original_meta_signature(self):
        self.assertEqual(self.send().outcome, forwarder.DELIVERED)
        h = self.n8n.requests[0]["headers"]
        self.assertEqual(h[forwarder.GATEWAY_HEADER.lower()], TOKEN)
        self.assertEqual(h["x-hub-signature-256"], ORIGINAL["signature_256"])           # both credentials travel together
        self.assertEqual(self.n8n.requests[0]["body"], RAW)

    def test_receiver_can_tell_gateway_requests_from_strangers(self):
        """What n8n's Header Auth does: only a request carrying the token is accepted."""
        self.send()
        with_token = self.n8n.requests[0]["headers"]
        forwarder.deliver(self.n8n.url, RAW, {"Content-Type": "application/json", "X-Hub-Signature-256": ORIGINAL["signature_256"]})
        without = self.n8n.requests[1]["headers"]
        accept = lambda h: hmac.compare_digest(h.get(forwarder.GATEWAY_HEADER.lower(), ""), TOKEN)
        self.assertTrue(accept(with_token))
        self.assertFalse(accept(without))                  # a validly Meta-signed body alone is not enough to pass the gateway check

    def test_no_token_configured_means_no_header_is_invented(self):
        self.send(token="")
        self.assertNotIn(forwarder.GATEWAY_HEADER.lower(), self.n8n.requests[0]["headers"])

    def test_token_never_appears_in_results_or_errors(self):
        for mode in (500, 403, 404, "redirect"):
            self.n8n.mode = mode
            r = self.send()
            self.assertNotIn(TOKEN, repr(r))
            self.assertNotIn(TOKEN, r.error)

    def test_token_is_not_replayed_to_a_redirect_target(self):
        self.n8n.mode = "redirect"
        self.send()
        self.assertEqual(len(self.n8n.requests), 1)         # redirects are never followed, so the token cannot be forwarded on

    def test_token_validation(self):
        self.assertEqual(forwarder.token_problem(TOKEN), "")
        self.assertEqual(forwarder.token_problem(""), forwarder.NOT_CONFIGURED)
        for bad in ("short", "x" * 31, "has space " + "x" * 30, "tab\t" + "x" * 40, "\u00e9" * 40):
            self.assertNotEqual(forwarder.token_problem(bad), "", bad)
        self.assertNotIn("short", forwarder.token_problem("short"))

    def test_cutover_is_blocked_without_a_valid_gateway_token(self):
        b = forwarder.cutover_blockers
        self.assertEqual(b(True, "on", "", ""), [])
        self.assertIn("WHATSAPP_N8N_GATEWAY_TOKEN", b(True, "on", "", forwarder.NOT_CONFIGURED)[0])
        self.assertIn("invalid", b(True, "on", "", "The gateway token must be at least 32 plain characters with no spaces.")[0])
        self.assertEqual(b(True, "off", forwarder.NOT_CONFIGURED, forwarder.NOT_CONFIGURED), [])    # forwarding explicitly off: n/a
        self.assertEqual(len(b(False, "on", forwarder.NOT_CONFIGURED, forwarder.NOT_CONFIGURED)), 3)


class ScheduleAndValidationTests(unittest.TestCase):
    def test_backoff_grows_and_exhausts(self):
        delays = [forwarder.retry_delay(n) for n in range(1, forwarder.MAX_ATTEMPTS)]
        self.assertEqual(delays[0], 30)
        self.assertEqual(delays, sorted(delays))
        self.assertTrue(all(d is not None for d in delays))
        self.assertIsNone(forwarder.retry_delay(forwarder.MAX_ATTEMPTS))
        self.assertGreater(sum(delays), 3 * 86400)               # survives a multi-day n8n outage

    def test_target_url_validation(self):
        ok = forwarder.validate_target_url
        self.assertEqual(ok("https://example.app.n8n.cloud/webhook/00000000-0000-0000-0000-000000000000", ["app.example.com"], "/engage/webhook/whatsapp/"), "")
        self.assertNotEqual(ok("http://n8n.example.com/x", ["app.example.com"]), "")                      # https only
        self.assertEqual(ok("http://127.0.0.1:5678/x", allow_http=True), "")
        self.assertNotEqual(ok("https://user:pw@n8n.example.com/x"), "")
        self.assertNotEqual(ok("ftp://n8n.example.com/x"), "")
        self.assertNotEqual(ok(""), "")
        self.assertNotEqual(ok("https://app.example.com/engage/webhook/whatsapp/", ["app.example.com"], "/engage/webhook/whatsapp/"), "")
        self.assertNotEqual(ok("https://APP.example.com/engage/webhook/whatsapp", ["app.example.com"], "/engage/webhook/whatsapp/"), "")
        self.assertEqual(ok("https://app.example.com/some/other/path", ["app.example.com"], "/engage/webhook/whatsapp/"), "")


class QueueDecisionTests(unittest.TestCase):
    """The decisions behind the Rev 3 fix: queueing never depends on the forward URL."""
    def test_mode_is_off_only_when_explicit(self):
        for v in ("off", "OFF", " 0 ", "false", "No", "disabled"):
            self.assertEqual(forwarder.forwarding_mode(v), "off", v)
        for v in ("", None, "on", "1", "true", "https://n8n.example.com/x", "garbage"):
            self.assertEqual(forwarder.forwarding_mode(v), "on", v)         # missing/odd values never switch queueing off

    def test_queue_decision_ignores_the_url_entirely(self):
        import inspect
        self.assertEqual(list(inspect.signature(forwarder.should_queue).parameters), ["mode", "looped"])
        self.assertTrue(forwarder.should_queue("on", False))
        self.assertFalse(forwarder.should_queue("on", True))                # loop guard
        self.assertFalse(forwarder.should_queue("off", False))              # explicit opt-out only

    def test_states(self):
        self.assertEqual(forwarder.forward_state("on", ""), "active")
        self.assertEqual(forwarder.forward_state("on", forwarder.NOT_CONFIGURED), "waiting")
        self.assertEqual(forwarder.forward_state("on", "The forward URL must be an https URL."), "misconfigured")
        self.assertEqual(forwarder.forward_state("off", forwarder.NOT_CONFIGURED), "off")

    def test_cutover_is_blocked_until_safe(self):
        b = forwarder.cutover_blockers
        self.assertEqual(b(True, "on", ""), [])
        self.assertEqual(b(True, "off", forwarder.NOT_CONFIGURED), [])
        self.assertEqual(len(b(False, "on", "")), 1)
        self.assertIn("WHATSAPP_N8N_FORWARD_URL", b(True, "on", forwarder.NOT_CONFIGURED)[0])
        self.assertIn("rejected", b(True, "on", "The forward URL must be an https URL.")[0])
        self.assertEqual(len(b(False, "on", forwarder.NOT_CONFIGURED)), 2)

    def test_verification_gate(self):
        blocked = ["x"]
        self.assertFalse(forwarder.verification_allowed(blocked, previously_verified=False))   # no accidental first cutover
        self.assertTrue(forwarder.verification_allowed(blocked, previously_verified=True))     # active webhook may re-verify
        self.assertTrue(forwarder.verification_allowed([], previously_verified=False))


if __name__ == "__main__":
    unittest.main()
