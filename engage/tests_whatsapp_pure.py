"""
Django-free tests for the WhatsApp Cloud API building blocks (crypto, signature, validators, Graph client, parser).
No network, no database, no real Meta calls: the HTTP layer is replaced by a scripted fake.
Run without Django:   python -m unittest engage.tests_whatsapp_pure -v     (from the project root)
"""
import datetime
import hashlib
import hmac
import unittest

import requests

from engage.whatsapp import crypto, parser, signature, validators
from engage.whatsapp.client import GraphClient, GraphError, message_id_from, sanitize

TOKEN = "EAAGsecretTOKENvalue1234567890abcdef"


# ------------------------------------------------------------------ crypto
class CryptoTests(unittest.TestCase):
    def setUp(self):
        self.key = crypto.generate_key()

    def test_round_trip_and_ciphertext_hides_plaintext(self):
        enc = crypto.encrypt(TOKEN, keys=self.key)
        self.assertNotIn(TOKEN, enc)
        self.assertNotIn("EAAG", enc)
        self.assertEqual(crypto.decrypt(enc, keys=self.key), TOKEN)

    def test_each_encryption_is_different(self):
        self.assertNotEqual(crypto.encrypt(TOKEN, keys=self.key), crypto.encrypt(TOKEN, keys=self.key))

    def test_wrong_key_cannot_decrypt(self):
        enc = crypto.encrypt(TOKEN, keys=self.key)
        with self.assertRaises(crypto.SecretDecryptError):
            crypto.decrypt(enc, keys=crypto.generate_key())

    def test_tampered_ciphertext_is_rejected(self):
        enc = crypto.encrypt(TOKEN, keys=self.key)
        bad = enc[:-4] + ("AAAA" if not enc.endswith("AAAA") else "BBBB")
        with self.assertRaises(crypto.SecretDecryptError):
            crypto.decrypt(bad, keys=self.key)

    def test_missing_or_invalid_key(self):
        for keys in ("", "   ", "not-a-fernet-key"):
            with self.assertRaises(crypto.SecretsNotConfigured):
                crypto.encrypt(TOKEN, keys=keys)
        self.assertFalse(crypto.is_configured(""))
        self.assertTrue(crypto.is_configured(self.key))

    def test_key_rotation_new_first_old_still_decrypts(self):
        old, new = crypto.generate_key(), crypto.generate_key()
        enc_old = crypto.encrypt(TOKEN, keys=old)
        self.assertEqual(crypto.decrypt(enc_old, keys=f"{new},{old}"), TOKEN)
        self.assertEqual(crypto.decrypt(crypto.encrypt(TOKEN, keys=f"{new},{old}"), keys=new), TOKEN)

    def test_cannot_encrypt_empty(self):
        with self.assertRaises(ValueError):
            crypto.encrypt("", keys=self.key)

    def test_mask_never_contains_the_secret(self):
        hint = crypto.last4(TOKEN)
        shown = crypto.mask(hint)
        self.assertEqual(hint, TOKEN[-4:])
        self.assertNotIn(TOKEN, shown)
        self.assertLessEqual(len(shown.replace("\u2022", "")), 4)
        self.assertEqual(crypto.last4("short"), "")
        self.assertEqual(crypto.mask(""), "")


# --------------------------------------------------------------- signature
def sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class SignatureTests(unittest.TestCase):
    body = b'{"object":"whatsapp_business_account","entry":[]}'

    def test_valid(self):
        self.assertTrue(signature.verify_signature("appsecret123456", self.body, sign("appsecret123456", self.body)))

    def test_wrong_secret_body_or_header(self):
        good = sign("appsecret123456", self.body)
        self.assertFalse(signature.verify_signature("another-secret-xx", self.body, good))
        self.assertFalse(signature.verify_signature("appsecret123456", self.body + b" ", good))
        self.assertFalse(signature.verify_signature("appsecret123456", self.body, None))
        self.assertFalse(signature.verify_signature("appsecret123456", self.body, ""))
        self.assertFalse(signature.verify_signature("appsecret123456", self.body, good.replace("sha256=", "sha1=")))
        self.assertFalse(signature.verify_signature("appsecret123456", self.body, good[len("sha256="):]))
        self.assertFalse(signature.verify_signature("", self.body, good))

    def test_non_ascii_header_does_not_raise(self):
        self.assertFalse(signature.verify_signature("appsecret123456", self.body, "sha256=\u00e9\u00e9"))

    def test_uppercase_hex_accepted(self):
        good = sign("appsecret123456", self.body)
        self.assertTrue(signature.verify_signature("appsecret123456", self.body, "sha256=" + good[7:].upper()))

    def test_challenge(self):
        ok = {"hub.mode": "subscribe", "hub.verify_token": "tok-123", "hub.challenge": "98765"}
        self.assertEqual(signature.verify_challenge(ok, "tok-123"), "98765")
        self.assertIsNone(signature.verify_challenge({**ok, "hub.verify_token": "nope"}, "tok-123"))
        self.assertIsNone(signature.verify_challenge({**ok, "hub.mode": "unsubscribe"}, "tok-123"))
        self.assertIsNone(signature.verify_challenge({**ok, "hub.challenge": ""}, "tok-123"))
        self.assertIsNone(signature.verify_challenge({k: v for k, v in ok.items() if k != "hub.verify_token"}, "tok-123"))
        self.assertIsNone(signature.verify_challenge(ok, ""))        # unconfigured token never verifies
        self.assertIsNone(signature.verify_challenge({**ok, "hub.verify_token": ""}, ""))


# -------------------------------------------------------------- validators
class ValidatorTests(unittest.TestCase):
    def test_ids(self):
        self.assertEqual(validators.clean_id(" 123456789012345 ", "x"), "123456789012345")
        for bad in ("", "abc", "12", "1" * 21, "123 456"):
            with self.assertRaises(ValueError):
                validators.clean_id(bad, "x")

    def test_graph_version(self):
        self.assertEqual(validators.clean_graph_version("v23.0"), "v23.0")
        for bad in ("23.0", "v23", "latest", "v1.2.3", "v23.0/../me"):
            with self.assertRaises(ValueError):
                validators.clean_graph_version(bad)

    def test_recipient(self):
        self.assertEqual(validators.normalize_recipient("+91 98765-43210"), "919876543210")
        for bad in ("9876543210", "123", "0919876543210", "abc", "+" + "1" * 16):
            with self.assertRaises(ValueError):
                validators.normalize_recipient(bad)

    def test_recipient_list(self):
        self.assertEqual(validators.parse_recipient_list("+91 98765 43210\n919876543210, +1 415 555 0100"),
                         ["919876543210", "14155550100"])
        with self.assertRaises(ValueError):
            validators.parse_recipient_list("9876543210")
        with self.assertRaises(ValueError):
            validators.parse_recipient_list("\n".join(f"+9198765{i:05d}" for i in range(21)))

    def test_template(self):
        self.assertEqual(validators.validate_template("order_update", "en_US"), ("order_update", "en_US"))
        for name, lang in (("Order Update", "en"), ("", "en"), ("ok", "english"), ("ok", ""), ("a-b", "en")):
            with self.assertRaises(ValueError):
                validators.validate_template(name, lang)

    def test_components(self):
        self.assertIsNone(validators.build_template_components([]))
        self.assertIsNone(validators.build_template_components(["  ", ""]))
        comp = validators.build_template_components(["Rahul", "line1\nline2   x"])
        self.assertEqual(comp, [{"type": "body", "parameters": [{"type": "text", "text": "Rahul"},
                                                                {"type": "text", "text": "line1 line2 x"}]}])
        with self.assertRaises(ValueError):
            validators.build_template_components(["x"] * 11)
        with self.assertRaises(ValueError):
            validators.build_template_components(["x" * 1025])

    def test_text(self):
        self.assertEqual(validators.clean_text_body("  hi "), "hi")
        for bad in ("", "   ", "x" * 1001):
            with self.assertRaises(ValueError):
                validators.clean_text_body(bad)

    def test_secret(self):
        self.assertEqual(validators.clean_secret(TOKEN, "Token"), TOKEN)
        for bad in ("short", "has space in it 123456", ""):
            with self.assertRaises(ValueError):
                validators.clean_secret(bad, "Token")


# ------------------------------------------------------------------ client
class FakeResp:
    def __init__(self, status=200, body=None, headers=None, bad_json=False):
        self.status_code, self._body, self.headers, self._bad = status, body if body is not None else {}, headers or {}, bad_json

    def json(self):
        if self._bad:
            raise ValueError("no json")
        return self._body


class FakeSession:
    def __init__(self, *script):
        self.script, self.calls = list(script), []

    def request(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make(*script, **kw):
    sleeps = []
    s = FakeSession(*script)
    return GraphClient(TOKEN, "v23.0", session=s, sleep=sleeps.append, **kw), s, sleeps


def err(status, code, message="boom", **extra):
    return FakeResp(status, {"error": {"message": message, "code": code, "fbtrace_id": "TRACE1", **extra}})


class ClientTests(unittest.TestCase):
    def test_success_and_request_shape(self):
        c, s, _ = make(FakeResp(200, {"display_phone_number": "+91 98765 43210", "verified_name": "Acme"}))
        data = c.get_phone_number("111222333")
        self.assertEqual(data["verified_name"], "Acme")
        call = s.calls[0]
        self.assertEqual(call["url"], "https://graph.facebook.com/v23.0/111222333")
        self.assertEqual(call["headers"]["Authorization"], f"Bearer {TOKEN}")
        self.assertEqual(call["timeout"], (5, 20))
        self.assertFalse(call["allow_redirects"])
        self.assertNotIn("access_token", str(call.get("params")))      # token only in the header, never the URL

    def test_invalid_token_error_is_structured_and_token_never_leaks(self):
        c, _, _ = make(err(401, 190, f"Invalid OAuth access token {TOKEN}"))
        with self.assertRaises(GraphError) as cm:
            c.get_waba("123456789")
        e = cm.exception
        self.assertEqual((e.status, e.code, e.fbtrace_id, e.kind), (401, 190, "TRACE1", "http"))
        for text in (str(e), e.message, repr(e.args), e.hint):
            self.assertNotIn(TOKEN, text)
            self.assertNotIn("EAAGsecret", text)
        self.assertIn("token", e.hint.lower())

    def test_get_retries_transient_5xx_then_succeeds(self):
        c, s, sleeps = make(err(503, None), err(500, None), FakeResp(200, {"id": "1"}))
        self.assertEqual(c.get_waba("123456789")["id"], "1")
        self.assertEqual(len(s.calls), 3)
        self.assertEqual(sleeps, [0.5, 1.0])

    def test_get_gives_up_after_max_attempts(self):
        c, s, _ = make(err(503, None), err(503, None), err(503, None))
        with self.assertRaises(GraphError) as cm:
            c.get_waba("123456789")
        self.assertEqual(len(s.calls), 3)
        self.assertTrue(cm.exception.transient)

    def test_get_timeout_retried_post_timeout_not(self):
        c, s, _ = make(requests.exceptions.ReadTimeout(), FakeResp(200, {"id": "1"}))
        self.assertEqual(c.get_waba("123456789")["id"], "1")
        c2, s2, _ = make(requests.exceptions.ReadTimeout(), FakeResp(200, {"messages": [{"id": "wamid.X"}]}))
        with self.assertRaises(GraphError) as cm:
            c2.send_text("111222333", "919876543210", "hi")
        self.assertEqual(len(s2.calls), 1)                              # no duplicate-risk retry
        self.assertEqual(cm.exception.kind, "timeout")
        self.assertTrue(cm.exception.outcome_unknown)

    def test_post_5xx_is_not_retried(self):
        c, s, _ = make(err(500, None), FakeResp(200, {"messages": [{"id": "wamid.X"}]}))
        with self.assertRaises(GraphError) as cm:
            c.send_text("111222333", "919876543210", "hi")
        self.assertEqual(len(s.calls), 1)
        self.assertTrue(cm.exception.outcome_unknown)

    def test_post_connect_timeout_is_retried_because_nothing_was_sent(self):
        c, s, _ = make(requests.exceptions.ConnectTimeout(), FakeResp(200, {"messages": [{"id": "wamid.X"}]}))
        self.assertEqual(message_id_from(c.send_text("111222333", "919876543210", "hi")), "wamid.X")
        self.assertEqual(len(s.calls), 2)

    def test_rate_limit_retried_with_capped_retry_after(self):
        c, s, sleeps = make(FakeResp(429, {"error": {"message": "slow", "code": 4}}, {"Retry-After": "120"}),
                            FakeResp(200, {"messages": [{"id": "wamid.X"}]}))
        c.send_text("111222333", "919876543210", "hi")
        self.assertEqual(len(s.calls), 2)
        self.assertEqual(sleeps, [5.0])                                 # 120s requested, capped at 5s

    def test_rate_limit_error_code_without_429_is_detected(self):
        c, _, _ = make(err(400, 130429), err(400, 130429), err(400, 130429))
        with self.assertRaises(GraphError) as cm:
            c.send_text("111222333", "919876543210", "hi")
        self.assertTrue(cm.exception.rate_limited)
        self.assertIn("rate", cm.exception.hint.lower())

    def test_non_transient_4xx_not_retried(self):
        c, s, _ = make(err(400, 100, "Invalid parameter"))
        with self.assertRaises(GraphError):
            c.get_phone_number("111222333")
        self.assertEqual(len(s.calls), 1)

    def test_unreadable_response(self):
        c, _, _ = make(FakeResp(200, bad_json=True))
        with self.assertRaises(GraphError) as cm:
            c.get_waba("123456789")
        self.assertEqual(cm.exception.kind, "invalid_response")

    def test_payload_shapes(self):
        c, s, _ = make(FakeResp(200, {"messages": [{"id": "w1"}]}), FakeResp(200, {"messages": [{"id": "w2"}]}))
        comps = validators.build_template_components(["Rahul"])
        c.send_template("111222333", "919876543210", "order_update", "en_US", comps)
        c.send_text("111222333", "919876543210", "hello")
        t = s.calls[0]["json"]
        self.assertEqual((t["messaging_product"], t["type"], t["to"]), ("whatsapp", "template", "919876543210"))
        self.assertEqual(t["template"], {"name": "order_update", "language": {"code": "en_US"}, "components": comps})
        x = s.calls[1]["json"]
        self.assertEqual((x["type"], x["text"]), ("text", {"preview_url": False, "body": "hello"}))
        self.assertTrue(s.calls[0]["url"].endswith("/111222333/messages"))

    def test_template_status_lookup_request(self):
        c, s, _ = make(FakeResp(200, {"data": [{"name": "t", "status": "APPROVED", "language": "en"}]}))
        c.get_template("123456789", "t")
        self.assertTrue(s.calls[0]["url"].endswith("/123456789/message_templates"))
        self.assertEqual(s.calls[0]["params"]["name"], "t")

    def test_message_id_from(self):
        self.assertEqual(message_id_from({"messages": [{"id": "wamid.A"}]}), "wamid.A")
        for bad in (None, {}, {"messages": []}, {"messages": ["x"]}, {"messages": [{}]}, "x"):
            self.assertIsNone(message_id_from(bad))

    def test_sanitize(self):
        self.assertNotIn(TOKEN, sanitize(f"bad token {TOKEN} here", (TOKEN,)))
        self.assertNotIn("EAAB", sanitize("token EAABxxxxxxxxxxxxxxxx leaked"))
        self.assertLessEqual(len(sanitize("x" * 5000)), 400)

    def test_client_requires_token(self):
        with self.assertRaises(ValueError):
            GraphClient("")


# ------------------------------------------------------------------ parser
def payload(value, phone_id="111222333"):
    value = {"messaging_product": "whatsapp", "metadata": {"display_phone_number": "919800000000", "phone_number_id": phone_id}, **value}
    return {"object": "whatsapp_business_account", "entry": [{"id": "999", "changes": [{"field": "messages", "value": value}]}]}


class ParserTests(unittest.TestCase):
    def test_incoming_text(self):
        ev = parser.parse_payload(payload({"contacts": [{"profile": {"name": "A"}, "wa_id": "919876543210"}],
                                           "messages": [{"from": "919876543210", "id": "wamid.IN1", "timestamp": "1700000000",
                                                         "type": "text", "text": {"body": "Hello"}}]}), "111222333")
        self.assertEqual(len(ev), 1)
        self.assertEqual((ev[0]["kind"], ev[0]["wamid"], ev[0]["from"], ev[0]["type"], ev[0]["text"]),
                         ("message", "wamid.IN1", "919876543210", "text", "Hello"))
        self.assertEqual(ev[0]["timestamp"], datetime.datetime(2023, 11, 14, 22, 13, 20, tzinfo=datetime.timezone.utc))

    def test_non_text_message_keeps_type_but_no_body(self):
        ev = parser.parse_payload(payload({"messages": [{"from": "919876543210", "id": "w", "timestamp": "1700000000",
                                                         "type": "image", "image": {"id": "m1", "caption": "private"}}]}))
        self.assertEqual((ev[0]["type"], ev[0]["text"]), ("image", ""))

    def test_statuses(self):
        ev = parser.parse_payload(payload({"statuses": [
            {"id": "wamid.O1", "status": "sent", "timestamp": "1700000001", "recipient_id": "919876543210"},
            {"id": "wamid.O1", "status": "delivered", "timestamp": "1700000002", "recipient_id": "919876543210"},
            {"id": "wamid.O1", "status": "read", "timestamp": "1700000003", "recipient_id": "919876543210"},
            {"id": "wamid.O2", "status": "failed", "timestamp": "1700000004", "recipient_id": "919876543210",
             "errors": [{"code": 131047, "title": "Re-engagement message"}]}]}))
        self.assertEqual([e["status"] for e in ev], ["sent", "delivered", "read", "failed"])
        self.assertEqual((ev[3]["error_code"], ev[3]["error_message"]), ("131047", "Re-engagement message"))

    def test_other_phone_number_is_ignored(self):
        p = payload({"statuses": [{"id": "w", "status": "sent", "timestamp": "1"}]}, phone_id="555")
        self.assertEqual(parser.parse_payload(p, "111222333"), [])
        self.assertEqual(len(parser.parse_payload(p)), 1)

    def test_unknown_and_malformed_input_never_raises(self):
        junk = [None, 5, "x", [], {}, {"object": "page"}, {"object": "whatsapp_business_account"},
                {"object": "whatsapp_business_account", "entry": "x"},
                {"object": "whatsapp_business_account", "entry": [None, 1, {"changes": "x"}, {"changes": [None, {"field": "x"}]}]},
                {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": "message_template_status_update", "value": {}}]}]},
                payload({"messages": [None, 5, {"id": ""}, {"from": "1"}], "statuses": [None, {"id": "w", "status": "weird"}, {"status": "sent"}]}),
                payload({"statuses": [{"id": "w", "status": "sent", "timestamp": "notanumber", "errors": "bad"}]})]
        for j in junk:
            self.assertIsInstance(parser.parse_payload(j, "111222333"), list)
        self.assertEqual(parser.parse_payload(junk[-1])[0]["timestamp"], None)

    def test_oversized_fields_are_truncated(self):
        ev = parser.parse_payload(payload({"messages": [{"from": "9" * 50, "id": "w" * 500, "timestamp": "1700000000",
                                                         "type": "text", "text": {"body": "x" * 9000}}]}))
        self.assertLessEqual(len(ev[0]["text"]), 4096)
        self.assertLessEqual(len(ev[0]["wamid"]), 128)
        self.assertLessEqual(len(ev[0]["from"]), 20)


if __name__ == "__main__":
    unittest.main()
