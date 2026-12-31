"""
Run:  python -m unittest tests_standalone.test_sync_health_logic -v      (project root; needs NO Django)

Queue-warning accuracy: the dashboard must tell "worker stopped", "n8n unreachable", "retrying", "delayed" and
"workflow disabled" apart, and must never report n8n as unreachable merely because an event is pending.
"""
import importlib.util
import pathlib
import unittest

_PATH = pathlib.Path(__file__).resolve().parent.parent / "crm" / "ops" / "sync_health.py"
_spec = importlib.util.spec_from_file_location("sync_health", _PATH)
sh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sh)

OLD = 1578          # the figure from the production warning: 26 min
ALIVE, DEAD = 5.0, 4000.0


def bl(**kw):
    base = {"sync_pending": 1, "sync_oldest_age_s": OLD, "sync_worker_age_s": ALIVE, "sync_n8n_failing": False,
            "sync_retrying": 0, "sync_enabled": True}
    base.update(kw)
    return base


class Classify(unittest.TestCase):
    def test_the_reported_incident_is_a_stopped_worker_not_n8n(self):
        # pending=1, oldest_age_s=1578, nothing ever drained it: a worker problem. n8n has not even been asked.
        self.assertEqual(sh.classify(bl(sync_worker_age_s=10 ** 9)), "worker_stopped")
        self.assertEqual(sh.classify(bl(sync_worker_age_s=DEAD)), "worker_stopped")

    def test_pending_alone_never_means_n8n_is_unreachable(self):
        self.assertEqual(sh.classify(bl()), "delayed")
        self.assertNotEqual(sh.classify(bl(sync_pending=500)), "n8n_unreachable")

    def test_n8n_unreachable_only_with_a_live_worker_and_recent_failures(self):
        self.assertEqual(sh.classify(bl(sync_n8n_failing=True)), "n8n_unreachable")
        self.assertEqual(sh.classify(bl(sync_n8n_failing=True, sync_worker_age_s=DEAD)), "worker_stopped")

    def test_retrying_is_reported_as_retrying(self):
        self.assertEqual(sh.classify(bl(sync_retrying=1)), "retrying")

    def test_young_queue_is_not_a_warning(self):
        for age in (0, 30, 599):
            self.assertEqual(sh.classify(bl(sync_oldest_age_s=age, sync_worker_age_s=DEAD)), "ok")
        self.assertEqual(sh.classify(bl(sync_pending=0, sync_oldest_age_s=0)), "ok")

    def test_disabled_workflow_is_its_own_state(self):
        self.assertEqual(sh.classify(bl(sync_enabled=False, sync_oldest_age_s=0)), "workflow_disabled")
        self.assertEqual(sh.classify(bl(sync_enabled=False, sync_pending=0, sync_oldest_age_s=0)), "ok")

    def test_unknown_worker_age_never_accuses_the_worker(self):
        self.assertEqual(sh.classify({"sync_oldest_age_s": 2400.0, "sync_pending": 9}), "delayed")   # the pre-existing analyzer test

    def test_missing_age_is_ok(self):
        self.assertEqual(sh.classify({}), "ok")


class Helpers(unittest.TestCase):
    def test_n8n_failing(self):
        f = sh.n8n_failing
        self.assertTrue(f(None, 60, False))                 # failed a minute ago, never succeeded
        self.assertTrue(f(600, 60, False))                  # failure newer than the last success
        self.assertFalse(f(30, 60, False))                  # succeeded after the failure: recovered
        self.assertFalse(f(None, None, False))              # no history
        self.assertFalse(f(None, 5000, False))              # old failure is history
        self.assertTrue(f(30, None, True))                  # breaker open overrides

    def test_worker_staleness(self):
        self.assertFalse(sh.worker_is_stale(None))
        self.assertFalse(sh.worker_is_stale(119))
        self.assertTrue(sh.worker_is_stale(120))


class Describe(unittest.TestCase):
    def test_every_kind_has_a_message_and_ok_has_none(self):
        data = bl(sync_retrying=2)
        self.assertIsNone(sh.describe("ok", data))
        codes = set()
        for kind in ("workflow_disabled", "worker_stopped", "n8n_unreachable", "retrying", "delayed"):
            code, title, rec = sh.describe(kind, data)
            self.assertTrue(title and rec)
            self.assertNotIn("{", title)
            codes.add(code)
        self.assertEqual(len(codes), 5)

    def test_worker_message_does_not_blame_n8n(self):
        _code, _title, rec = sh.describe("worker_stopped", bl())
        self.assertIn("n8n is not implicated", rec)

    def test_old_code_name_is_kept_for_the_generic_case(self):
        self.assertEqual(sh.describe("delayed", bl())[0], "sync_delayed")


if __name__ == "__main__":
    unittest.main()
