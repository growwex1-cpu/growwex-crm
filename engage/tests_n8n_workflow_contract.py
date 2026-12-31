"""
Contract tests against the REAL n8n 'WhatsApp Delivery Status' workflow logic (a redacted export is kept in docs/n8n/).
They execute the workflow's own Code-node JavaScript with Node against mocked Meta payloads and check the patched copy
produced by scripts/make_n8n_gateway_patch.py. No n8n, no Meta, no network; the live workflow is never touched.
Skipped automatically if `node` is not installed.     python -m unittest engage.tests_n8n_workflow_contract -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import make_n8n_gateway_patch as patcher  # noqa: E402

FIXTURE = os.path.join(ROOT, "docs", "n8n", "whatsapp_delivery_status.redacted.json")
HARNESS = os.path.join(ROOT, "scripts", "n8n_workflow_harness.js")


def run_harness(path):
    out = subprocess.run(["node", HARNESS, path, "--json"], capture_output=True, text=True, timeout=60, check=True).stdout
    return json.loads(out)


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class OriginalWorkflowBehaviourTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = run_harness(FIXTURE)

    def test_fixture_is_redacted_and_has_the_expected_shape(self):
        raw = open(FIXTURE, encoding="utf-8").read()
        self.assertIn(patcher.PLACEHOLDER, raw)
        self.assertNotIn("webhookId", raw)
        m = self.r["_meta"]
        self.assertEqual(m["webhooks"], [{"name": "Meta Webhook (GET + POST)", "path": "whatsapp-webhook", "methods": "GET+POST", "auth": "none", "feeds_classify": True}])

    def test_get_verification(self):
        self.assertEqual((self.r["get_verification_valid"]["route"], self.r["get_verification_valid"]["valid"]), ("Respond Challenge (200)", True))
        self.assertEqual((self.r["get_verification_wrong_token"]["route"], self.r["get_verification_wrong_token"]["valid"]), ("Respond Forbidden (403)", False))

    def test_incoming_message_and_each_status(self):
        self.assertEqual(self.r["incoming_message"]["messages"], ["wamid.IN1:Namaste"])
        for st in ("sent", "delivered", "read"):
            self.assertEqual(self.r["status_" + st]["statuses"], [f"{st}:wamid.OUT1"], st)
        self.assertEqual(self.r["status_failed"]["statuses"], ["failed:wamid.OUT2"])
        self.assertEqual(self.r["_failed_error_fields"], 131047)

    def test_forwarded_requests_classify_exactly_like_direct_ones(self):
        self.assertEqual(self.r["forwarded_by_growwex_same_as_direct"]["statuses"], self.r["status_delivered"]["statuses"])
        self.assertEqual(self.r["forwarded_by_growwex_same_as_direct"]["route"], "Extract Statuses")

    def test_known_gap_a_payload_with_statuses_and_messages_drops_the_messages(self):
        """CONFIRMED defect in the existing workflow (independent of Growwex): the IF routes on has_statuses only."""
        self.assertEqual(self.r["mixed_messages_and_statuses_as_wired"]["statuses"], ["delivered:wamid.MIX_S"])
        self.assertEqual(self.r["mixed_messages_and_statuses_as_wired"]["messages"], [])
        self.assertEqual(self.r["two_entries_one_status_one_message_as_wired"]["messages"], [])
        self.assertEqual(self.r["mixed_if_both_branches_were_wired"]["messages"], ["wamid.MIX_M:Reply"])   # fix is possible without touching the Code nodes

    def test_n8n_has_no_duplicate_protection_and_other_payloads_produce_nothing(self):
        self.assertEqual(self.r["duplicate_delivery_processed_twice"], [1, 1])
        for k in ("other_payload_field", "unknown_payload"):
            self.assertEqual((self.r[k]["statuses"], self.r[k]["messages"]), ([], []))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class PatchedCopyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = json.load(open(FIXTURE, encoding="utf-8"))
        cls.tmp = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)

    def build(self, **kw):
        wf = patcher.patch(self.src, **kw)
        path = os.path.join(self.tmp, "wf.json")
        json.dump(wf, open(path, "w", encoding="utf-8"))
        return wf, run_harness(path)

    def test_original_trigger_is_untouched_and_gateway_trigger_is_authenticated(self):
        wf, r = self.build()
        hooks = {h["name"]: h for h in r["_meta"]["webhooks"]}
        self.assertEqual((hooks["Meta Webhook (GET + POST)"]["path"], hooks["Meta Webhook (GET + POST)"]["auth"]), ("whatsapp-webhook", "none"))   # rollback target intact
        gw = hooks[patcher.GATEWAY_NODE]
        self.assertEqual((gw["path"], gw["methods"], gw["auth"], gw["feeds_classify"]), ("whatsapp-gateway", "POST", "headerAuth", True))
        self.assertFalse(wf["active"])
        for k in ("id", "versionId"):
            self.assertNotIn(k, wf)

    def test_code_nodes_are_unchanged_except_for_the_token_placeholder(self):
        wf, _ = self.build()
        before = {n["name"]: n["parameters"].get("jsCode") for n in self.src["nodes"]}
        for n in wf["nodes"]:
            if n["type"].endswith("code"):
                self.assertEqual(n["parameters"]["jsCode"], before[n["name"]], n["name"])

    def test_both_messages_and_statuses_are_now_processed(self):
        _, r = self.build()
        self.assertEqual(r["_meta"]["both_branches_wired"], True)
        self.assertEqual(r["mixed_messages_and_statuses_as_wired"]["statuses"], ["delivered:wamid.MIX_S"])
        self.assertEqual(r["mixed_messages_and_statuses_as_wired"]["messages"], ["wamid.MIX_M:Reply"])
        self.assertEqual(r["two_entries_one_status_one_message_as_wired"]["messages"], ["wamid.E2:Hi"])

    def test_single_type_behaviour_is_identical_to_the_original(self):
        _, patched = self.build()
        original = run_harness(FIXTURE)
        for k in ("incoming_message", "status_sent", "status_delivered", "status_read", "status_failed", "get_verification_valid", "get_verification_wrong_token"):
            self.assertEqual(patched[k]["statuses"], original[k]["statuses"], k)
            self.assertEqual(patched[k]["messages"], original[k]["messages"], k)
            self.assertEqual(patched[k]["valid"], original[k]["valid"], k)

    def test_routing_fix_can_be_skipped(self):
        _, r = self.build(both_branches=False)
        self.assertEqual((r["_meta"]["both_branches_wired"], r["mixed_messages_and_statuses_as_wired"]["messages"]), (False, []))

    def test_staging_copy_cannot_collide_with_the_live_paths(self):
        wf, r = self.build(staging=True)
        paths = sorted(h["path"] for h in r["_meta"]["webhooks"])
        self.assertEqual(paths, ["whatsapp-gateway-staging", "whatsapp-webhook-staging"])
        self.assertTrue(wf["name"].endswith("[STAGING]"))

    def test_the_hardcoded_verify_token_is_never_carried_into_the_copy(self):
        wf, _ = self.build()
        self.assertEqual(wf["nodes"][[n["name"] for n in wf["nodes"]].index("Classify Request")]["parameters"]["jsCode"].count(patcher.PLACEHOLDER), 1)

    def test_patcher_refuses_to_guess_if_the_token_assignment_is_missing(self):
        import copy
        broken = copy.deepcopy(self.src)
        for n in broken["nodes"]:
            if n["name"] == "Classify Request":
                n["parameters"]["jsCode"] = "return [];"
        with self.assertRaises(SystemExit):
            patcher.patch(broken)


if __name__ == "__main__":
    unittest.main()
