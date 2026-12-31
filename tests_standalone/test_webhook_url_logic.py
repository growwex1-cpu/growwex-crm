"""
Run:  python -m unittest tests_standalone.test_webhook_url_logic -v      (from the project root; needs NO Django)

The pure rules behind Settings > Integrations > n8n Automation: URL validation (https, no credentials, no private
network), masking and redaction. crm/webhook_urls.py deliberately has no Django imports so this runs anywhere.
"""
import importlib.util
import pathlib
import unittest

_PATH = pathlib.Path(__file__).resolve().parent.parent / "crm" / "webhook_urls.py"
_spec = importlib.util.spec_from_file_location("webhook_urls", _PATH)
wu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wu)

SECRET = "s3cr3t-token-abc123def456"
GOOD = f"https://example.app.n8n.cloud/webhook/{SECRET}"


class ValidateUrl(unittest.TestCase):
    def test_accepts_https_production_url_and_blank(self):
        self.assertEqual(wu.validate_url(GOOD), "")
        self.assertEqual(wu.validate_url(""), "")
        self.assertEqual(wu.validate_url("   "), "")

    def test_blank_can_be_refused(self):
        self.assertNotEqual(wu.validate_url("", allow_blank=False), "")

    def test_plain_http_only_when_allowed(self):
        self.assertNotEqual(wu.validate_url("http://n8n.example.com/x"), "")
        self.assertEqual(wu.validate_url("http://n8n.example.com/x", allow_http=True), "")

    def test_rejects_other_schemes_and_junk(self):
        for url in ["ftp://n8n.example.com/x", "javascript:alert(1)", "not a url", "https://", "//n8n.example.com/x",
                    "https://n8n.example.com/a b", "https://n8n.example.com/x#frag", "https://n8n.example.com:99999/x",
                    "https://" + "a" * 600]:
            with self.subTest(url=url[:50]):
                self.assertNotEqual(wu.validate_url(url), "")

    def test_rejects_embedded_credentials(self):
        self.assertIn("credentials", wu.validate_url("https://user:pw@n8n.example.com/x"))

    def test_rejects_private_and_internal_destinations(self):
        for url in ["https://localhost/x", "https://LOCALHOST./x", "https://127.0.0.1/x", "https://127.1.2.3/x",
                    "https://10.0.0.5/x", "https://172.16.0.1/x", "https://192.168.1.1/x", "https://169.254.169.254/latest/meta-data",
                    "https://0.0.0.0/x", "https://[::1]/x", "https://[fe80::1]/x", "https://[fc00::1]/x", "https://[::ffff:10.0.0.1]/x",
                    "https://2130706433/x", "https://0x7f000001/x", "https://metadata.google.internal/x", "https://db.internal/x",
                    "https://printer.local/x", "https://nas.lan/x"]:
            with self.subTest(url=url):
                self.assertIn("private or internal", wu.validate_url(url))

    def test_public_ip_literal_is_allowed(self):
        self.assertEqual(wu.validate_url("https://8.8.8.8/x"), "")


class Keys(unittest.TestCase):
    def test_valid_and_invalid_keys(self):
        for key in ["lead_sync", "custom_workflow_1", "abc"]:
            self.assertEqual(wu.validate_key(key), "", key)
        for key in ["", "ab", "1abc", "Lead_Sync", "lead-sync", "lead sync", "a" * 61, "_abc"]:
            self.assertNotEqual(wu.validate_key(key), "", key)

    def test_slugify_produces_valid_keys(self):
        self.assertEqual(wu.slugify_key("Loan Approval Alert!"), "loan_approval_alert")
        self.assertEqual(wu.validate_key(wu.slugify_key("2nd Workflow")), "")
        self.assertEqual(wu.slugify_key("!!!"), "")


class MaskAndRedact(unittest.TestCase):
    def test_mask_hides_the_secret_path(self):
        masked = wu.mask_url(GOOD)
        self.assertIn("example.app.n8n.cloud", masked)
        self.assertNotIn(SECRET, masked)
        self.assertNotIn("abc123def456", masked)

    def test_mask_of_blank_and_garbage(self):
        self.assertEqual(wu.mask_url(""), "")
        self.assertNotIn("garbage", wu.mask_url("garbage"))

    def test_redact_removes_url_path_token_and_any_other_url(self):
        text = (f"HTTPSConnectionPool(host='example.app.n8n.cloud'): Max retries exceeded with url: /webhook/{SECRET} "
                f"| 500 Server Error for url: {GOOD} | see https://other.example.com/x?token=zzz")
        out = wu.redact_text(text, GOOD)
        self.assertNotIn(SECRET, out)
        self.assertNotIn("https://", out)
        self.assertIn("Max retries exceeded", out)           # still readable

    def test_redact_keeps_ordinary_text(self):
        self.assertEqual(wu.redact_text("The request timed out.", GOOD), "The request timed out.")
        self.assertEqual(wu.redact_text(None), "")


if __name__ == "__main__":
    unittest.main()
