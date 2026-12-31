"""
Adaptive / autonomous-management tests: workload classes + admission control, versioned bounded policy, action registry
(preconditions, confirmations, evaluation, rollback, escalation), SQL-shape instrumentation, cache telemetry and
single-flight, inventory. Mostly deterministic unit tests; the HTTP ones use the isolated test database.

    python manage.py test crm.tests_hardening_autonomy --settings=kota_money.settings_test -v 2
"""
import threading
import time
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

import importlib

from django.conf import settings

from . import cache_utils
from .models import AuditLog
from .ops import actions, analyzer, fingerprint, inventory, metrics, policy, service, workload
from .ops.middleware import OpsMiddleware
from .tests_hardening_ops import snap

User = get_user_model()
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "crm-hardening-tests"}}


def all_route_names():
    out = []

    def walk(patterns):
        for p in patterns:
            if hasattr(p, "url_patterns"):
                if str(p.pattern).startswith("admin/"):
                    continue                  # Django's own admin site is not part of the application
                walk(p.url_patterns)
            elif getattr(p, "name", None):
                out.append(p.name)
    walk(importlib.import_module(settings.ROOT_URLCONF).urlpatterns)
    return out


# ------------------------------------------------------------------ fingerprints
class FingerprintTests(SimpleTestCase):
    def test_same_shape_same_id_whatever_the_values_or_columns(self):
        a = 'SELECT "t"."id", "t"."name" FROM "t" WHERE "t"."id" = %s LIMIT 21'
        b = 'SELECT "t"."id" FROM "t" WHERE "t"."id" = 77 LIMIT 21'
        self.assertEqual(fingerprint.fingerprint(a)[0], fingerprint.fingerprint(b)[0])
        self.assertEqual(fingerprint.fingerprint("SELECT a FROM t WHERE id IN (%s, %s, %s)")[0],
                         fingerprint.fingerprint("SELECT b FROM t WHERE id IN (%s, %s)")[0])   # IN-list length does not matter

    def test_different_tables_differ_and_literals_never_survive(self):
        self.assertNotEqual(fingerprint.fingerprint("SELECT a FROM t WHERE x=1")[0], fingerprint.fingerprint("SELECT a FROM u WHERE x=1")[0])
        text = fingerprint.normalize("SELECT a FROM t WHERE phone = '9876543210' AND n = 5")
        self.assertNotIn("9876543210", text)
        self.assertNotIn("5", text.replace("?", ""))

    def test_odd_inputs_do_not_raise(self):
        for sql in ("", None, "x" * 5000):
            fingerprint.fingerprint(sql)
        self.assertLessEqual(len(fingerprint.normalize("SELECT a FROM t WHERE " + "x = 1 AND " * 500)), fingerprint.MAX_LEN)


class QueryStatsTests(SimpleTestCase):
    def test_table_is_bounded_and_evicts_the_cheapest_shape(self):
        q = metrics.QueryStats(maxlen=3)
        for i, ms in enumerate((5, 50, 20)):
            q.observe(f"id{i}", f"shape{i}", 1, ms, "r")
        q.observe("big", "shapeX", 1, 100, "r")
        ids = {r["id"] for r in q.top(10)}
        self.assertEqual(len(ids), 3)
        self.assertNotIn("id0", ids)
        self.assertIn("big", ids)

    def test_nplus1_window_and_dedupe(self):
        q = metrics.QueryStats()
        q.record_nplus1("lead_list", "a", "SELECT ...", 30, now=1000.0)
        q.record_nplus1("lead_list", "a", "SELECT ...", 45, now=1001.0)
        q.record_nplus1("old", "b", "SELECT ...", 99, now=1.0)
        rows = q.nplus1(300, now=1100.0)
        self.assertEqual([(r["route"], r["repeats"]) for r in rows], [("lead_list", 45)])


@override_settings(ATTENDANCE_ENFORCED=False, OPS_NPLUS1_REPEATS=15)
class SqlInstrumentationTests(TestCase):
    def setUp(self):
        metrics.query_stats.clear()
        metrics.collector.clear()
        self.user = User.objects.create_user("u1", password="pw")

    def run_view(self, n_queries):
        def view(request):
            from django.http import HttpResponse
            for _ in range(n_queries):
                User.objects.filter(pk=self.user.pk).first()
            return HttpResponse("ok")
        return OpsMiddleware(view)(RequestFactory().get("/x/"))

    @override_settings(OPS_QUERY_SAMPLE_RATE=1.0)
    def test_repeated_query_shape_is_flagged_as_n_plus_one(self):
        self.run_view(20)
        suspects = metrics.query_stats.nplus1(300)
        self.assertEqual(len(suspects), 1)
        self.assertGreaterEqual(suspects[0]["repeats"], 20)
        self.assertNotIn(str(self.user.pk) + "'", suspects[0]["shape"])
        self.assertTrue(metrics.query_stats.top(3))

    @override_settings(OPS_QUERY_SAMPLE_RATE=1.0)
    def test_a_few_queries_are_not_flagged(self):
        self.run_view(5)
        self.assertEqual(metrics.query_stats.nplus1(300), [])

    @override_settings(OPS_QUERY_SAMPLE_RATE=0.0)
    def test_sampling_off_records_counts_but_no_shapes(self):
        self.run_view(20)
        self.assertEqual(metrics.query_stats.top(3), [])
        self.assertGreaterEqual(metrics.collector.summary()["avg_queries"], 20)


class AnalyzerNewRulesTests(SimpleTestCase):
    def test_n_plus_one_cache_and_database_rules(self):
        f = analyzer.analyze(snap(
            queries={"top": [], "nplus1": [{"route": "all_leads", "id": "x", "shape": "SELECT ...", "repeats": 40}]},
            cache={"analytics_perf": {"hits": 5, "misses": 400, "hit_rate": 0.012}},
            pg={"connections": 90, "max_connections": 100, "lock_waits": 2, "longest_txn_s": 120.0}))
        self.assertEqual({x.code for x in f}, {"n_plus_one_detected", "cache_ineffective", "db_connections_high", "db_lock_waits", "long_transaction"})

    def test_quiet_extras_produce_nothing(self):
        self.assertEqual(analyzer.analyze(snap(cache={"analytics_perf": {"hits": 90, "misses": 10, "hit_rate": 0.9}},
                                               pg={"connections": 10, "max_connections": 100, "lock_waits": 0, "longest_txn_s": 0.0})), [])


# ------------------------------------------------------------------ workload classes + admission
class ClassificationTests(SimpleTestCase):
    def test_critical_business_paths_are_critical(self):
        for name in ("login", "api_lead_create", "api_calling_sync", "activity_signal", "attendance_start", "lead_create", "contact_action"):
            self.assertEqual(workload.classify(name, "GET"), workload.CRITICAL, name)
            self.assertEqual(workload.classify(name, "POST"), workload.CRITICAL, name)

    def test_writes_are_never_heavy_or_deferrable(self):
        for name in workload.HEAVY_ROUTES:
            self.assertEqual(workload.classify(name, "GET"), workload.HEAVY)
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                self.assertNotEqual(workload.classify(name, method), workload.HEAVY, (name, method))

    def test_unknown_routes_default_to_never_deferred(self):
        self.assertEqual(workload.classify("some_future_page", "GET"), workload.INTERACTIVE)
        self.assertEqual(workload.classify(None, "POST"), workload.INTERACTIVE)

    def test_class_sets_do_not_overlap_and_only_name_real_routes(self):
        sets = [workload.CRITICAL_ROUTES, workload.HEAVY_ROUTES, workload.BACKGROUND_ROUTES, workload.INTERACTIVE_ROUTES]
        for i, a in enumerate(sets):
            for b in sets[i + 1:]:
                self.assertEqual(a & b, set())
        real = set(all_route_names())
        self.assertEqual(workload.classified_names() - real, set(), "classification names a route that does not exist")

    def test_every_route_is_classified(self):
        """Fails when someone adds a route without deciding its workload class (the 'new feature' tripwire)."""
        self.assertEqual(sorted(set(all_route_names()) - workload.classified_names()), [])


@override_settings(ATTENDANCE_ENFORCED=False, OPS_ADMISSION_CONTROL=True)
class AdmissionControlTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        workload.reset()
        metrics.collector.clear()
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True)
        self.c = Client()
        self.c.force_login(self.admin)

    def statuses(self, name, n):
        return [self.c.get(reverse(name)).status_code for _ in range(n)]

    def test_nothing_is_deferred_when_the_mitigation_is_off(self):
        self.assertEqual(set(self.statuses("performance", 6)), {200})

    def test_heavy_gets_are_deferred_with_a_fair_share_admitted(self):
        self.assertTrue(actions.apply("defer_heavy_requests", reason="test")[0])
        got = self.statuses("performance", 12)
        self.assertEqual(got.count(200), 3)                       # 1 in 4 admitted -> no starvation
        self.assertEqual(got.count(503), 9)
        self.assertEqual(got[:4], [503, 503, 503, 200])
        r = self.c.get(reverse("performance"))
        self.assertEqual(r["Retry-After"], "30")

    def test_critical_and_interactive_routes_are_never_deferred(self):
        actions.apply("defer_heavy_requests", reason="test")
        self.assertEqual(Client().get(reverse("healthz")).status_code, 200)
        self.assertEqual(Client().get(reverse("login")).status_code, 200)
        self.assertEqual(Client().post(reverse("login"), {"username": "x", "password": "y"}).status_code, 200)
        self.assertEqual(set(self.statuses("lead_create", 5)), {200})
        self.assertEqual(set(self.statuses("staff_list", 5)), {200})

    def test_writes_to_heavy_routes_are_never_deferred(self):
        actions.apply("defer_heavy_requests", reason="test")
        request = RequestFactory().post(reverse("leads_export"))
        self.assertIsNone(workload.check(request, actions, policy))

    def test_deferrals_do_not_inflate_the_error_rate(self):
        actions.apply("defer_heavy_requests", reason="test")
        self.statuses("performance", 3)
        s = metrics.collector.summary()
        self.assertEqual(s["error_rate"], 0.0)
        self.assertEqual(s["count"], 0)                           # deferred requests are not "work done"
        self.assertEqual(workload.shed_total["count"], 3)

    def test_admission_failure_never_breaks_a_request(self):
        actions.apply("defer_heavy_requests", reason="test")
        with mock.patch.object(workload, "classify", side_effect=RuntimeError("bug")):
            self.assertEqual(self.c.get(reverse("performance")).status_code, 200)

    @override_settings(OPS_RECOVERY_STEPS=0)          # no gradual ramp: back to normal at once (the ramp has its own tests)
    def test_rolling_back_ends_deferral(self):
        actions.apply("defer_heavy_requests", reason="test")
        actions.rollback("defer_heavy_requests")
        self.assertEqual(set(self.statuses("performance", 4)), {200})


# ------------------------------------------------------------------ policy
class PolicyTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_defaults(self):
        cur = policy.current()
        self.assertEqual((cur["version"], cur["ttl_multiplier"], cur["shed_admit_every"]), (0, 5, 4))

    def test_manual_changes_are_clamped_to_hard_bounds(self):
        self.assertTrue(policy.change({"ttl_multiplier": 99, "shed_admit_every": 0}, "t", automatic=False)[0])
        cur = policy.current()
        self.assertEqual((cur["ttl_multiplier"], cur["shed_admit_every"]), (10, 2))

    def test_automatic_changes_are_one_step_and_rate_limited(self):
        self.assertTrue(policy.change({"ttl_multiplier": 9}, "t", predicted="p")[0])
        self.assertEqual(policy.current()["ttl_multiplier"], 6)                        # 5 -> 6, never 5 -> 9
        ok, msg = policy.change({"ttl_multiplier": 7}, "again")
        self.assertEqual((ok, msg), (False, "policy cooldown"))
        self.assertEqual(policy.current()["version"], 1)

    def test_bounds_hold_for_any_number_of_manual_and_automatic_changes(self):
        for target in (10, 10, 10, 1, 1, 1, 50, -4):
            policy.change({"ttl_multiplier": target, "shed_admit_every": target}, "t", automatic=False)
            cur = policy.current()
            self.assertTrue(1 <= cur["ttl_multiplier"] <= 10 and 2 <= cur["shed_admit_every"] <= 10)

    def test_every_change_is_a_versioned_audit_entry_with_reason_and_prediction(self):
        policy.change({"ttl_multiplier": 8}, "report latency", predicted="p95 -10%", automatic=False)
        e = AuditLog.objects.get(action="ops_policy_change")
        self.assertEqual((e.details["version"], e.details["previous"]["ttl_multiplier"], e.details["predicted"]), (1, 5, "p95 -10%"))

    def test_rollback_restores_an_old_version_as_a_new_version(self):
        policy.change({"ttl_multiplier": 8}, "a", automatic=False)
        policy.change({"ttl_multiplier": 3}, "b", automatic=False)
        self.assertTrue(policy.rollback_to(1)[0])
        cur = policy.current()
        self.assertEqual((cur["ttl_multiplier"], cur["version"]), (8, 3))
        self.assertEqual(len(policy.history(10)), 3)                                   # history is never rewritten
        self.assertFalse(policy.rollback_to(99)[0])

    def test_policy_survives_a_cache_flush(self):
        policy.change({"ttl_multiplier": 7}, "a", automatic=False)
        cache.clear()
        self.assertEqual(policy.current()["ttl_multiplier"], 7)

    def test_no_change_within_bounds_is_not_logged(self):
        self.assertEqual(policy.change({"ttl_multiplier": 5}, "same", automatic=False)[0], False)
        self.assertFalse(AuditLog.objects.filter(action="ops_policy_change").exists())

    def test_cache_multiplier_follows_the_policy(self):
        policy.change({"ttl_multiplier": 8}, "a", automatic=False)
        actions.apply("extend_report_cache", reason="t")
        self.assertEqual(actions.ttl_multiplier(), 8)


# ------------------------------------------------------------------ action framework
class RegistryTests(SimpleTestCase):
    REQUIRED = ("label", "effect", "risk", "triggers", "scope", "duration_setting", "success", "rollback", "escalation", "requires_approval")

    def test_every_action_declares_its_full_contract(self):
        for name, meta in actions.ALLOWED.items():
            for key in self.REQUIRED:
                self.assertIn(key, meta, f"{name}.{key}")
            self.assertEqual(meta["risk"], "low")
            self.assertFalse(meta["requires_approval"])      # anything needing approval must not be automatic at all

    def test_high_impact_operations_have_no_code_path(self):
        self.assertEqual({"extend_report_cache", "defer_heavy_requests"}, set(actions.ALLOWED))
        for name in actions.NOT_AUTOMATABLE:
            self.assertNotIn(name, actions.ALLOWED)

    def test_judge_outcomes(self):
        b = {"p95_ms": 1000.0, "error_rate": 0.0}
        self.assertEqual(actions.judge(b, {"p95_ms": 800.0, "error_rate": 0.0}), "improved")
        self.assertEqual(actions.judge(b, {"p95_ms": 1050.0, "error_rate": 0.0}), "neutral")
        self.assertEqual(actions.judge(b, {"p95_ms": 1300.0, "error_rate": 0.0}), "worse")
        self.assertEqual(actions.judge(b, {"p95_ms": 900.0, "error_rate": 0.05}), "worse")
        self.assertEqual(actions.judge({"p95_ms": None}, {"p95_ms": 5.0}), "neutral")


@override_settings(OPS_AUTO_MITIGATION=True)
class ConfirmationAndEvaluationTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.bad = snap(requests={"p95_ms": 5000.0, "routes": [{"route": "performance", "count": 50, "p95_ms": 5000.0, "avg_queries": 9, "errors": 0}]})

    @override_settings(OPS_CONFIRMATIONS=2)
    def test_an_automatic_action_needs_consecutive_confirmations(self):
        self.assertEqual(service.run_diagnostics(snapshot=self.bad, use_ai=False)["mitigations"], [])
        self.assertFalse(actions.is_active("extend_report_cache"))
        r = service.run_diagnostics(snapshot=self.bad, use_ai=False)
        self.assertIn("extend_report_cache", [m["action"] for m in r["mitigations"]])

    @override_settings(OPS_CONFIRMATIONS=2)
    def test_a_lapse_in_the_condition_resets_the_confidence(self):
        service.run_diagnostics(snapshot=self.bad, use_ai=False)
        service.run_diagnostics(snapshot=snap(), use_ai=False)
        self.assertEqual(service.run_diagnostics(snapshot=self.bad, use_ai=False)["mitigations"], [])

    @override_settings(OPS_CONFIRMATIONS=1)
    def test_defer_requires_critical_evidence(self):
        warn_only = snap(requests={"p95_ms": 2000.0, "routes": [{"route": "lead_list", "count": 50, "p95_ms": 2000.0, "avg_queries": 9, "errors": 0}]})
        service.run_diagnostics(snapshot=warn_only, use_ai=False)
        self.assertFalse(actions.is_active("defer_heavy_requests"))
        service.run_diagnostics(snapshot=self.bad, use_ai=False)
        self.assertTrue(actions.is_active("defer_heavy_requests"))

    @override_settings(OPS_CONFIRMATIONS=1)
    def test_applied_actions_record_their_contract_in_the_audit_log(self):
        service.run_diagnostics(snapshot=self.bad, use_ai=False)
        e = AuditLog.objects.get(action="ops_mitigation_applied", details__action="extend_report_cache")
        for key in ("scope", "success_criterion", "rollback", "before", "expires_in_seconds"):
            self.assertIn(key, e.details)

    @override_settings(OPS_CONFIRMATIONS=1)
    def test_a_harmful_action_is_rolled_back_escalated_and_the_policy_steps_down(self):
        service.run_diagnostics(snapshot=self.bad, use_ai=False)
        worse = snap(requests={"p95_ms": 8000.0, "routes": [{"route": "performance", "count": 50, "p95_ms": 8000.0, "avg_queries": 9, "errors": 0}]})
        later = time.time() + 200
        with mock.patch("crm.ops.service.time.time", return_value=later):
            r = service.run_diagnostics(snapshot=worse, use_ai=False)
        outcomes = {e["action"]: e["outcome"] for e in r["evaluated"]}
        self.assertEqual(outcomes["extend_report_cache"], "worse")
        self.assertFalse(actions.is_active("extend_report_cache"))
        self.assertTrue(AuditLog.objects.filter(action="ops_escalation").exists())
        self.assertEqual(policy.current()["ttl_multiplier"], 4)
        ev = AuditLog.objects.get(action="ops_action_evaluated", details__action="extend_report_cache")
        self.assertIn("predicted", ev.details)
        self.assertIn("observed", ev.details)

    @override_settings(OPS_CONFIRMATIONS=1)
    def test_a_helpful_action_lets_the_controller_take_one_bounded_step(self):
        service.run_diagnostics(snapshot=self.bad, use_ai=False)
        better = snap(requests={"p95_ms": 1000.0})
        with mock.patch("crm.ops.service.time.time", return_value=time.time() + 200):
            r = service.run_diagnostics(snapshot=better, use_ai=False)
        self.assertEqual({e["action"]: e["outcome"] for e in r["evaluated"]}["extend_report_cache"], "improved")
        self.assertEqual(policy.current()["ttl_multiplier"], 6)
        self.assertFalse(AuditLog.objects.filter(action="ops_escalation").exists())

    @override_settings(OPS_CONFIRMATIONS=1)
    def test_recovery_before_the_waiting_period_still_counts_as_evidence(self):
        service.run_diagnostics(snapshot=self.bad, use_ai=False)
        r = service.run_diagnostics(snapshot=snap(requests={"p95_ms": 900.0}), use_ai=False)
        self.assertIn("extend_report_cache", r["rolled_back"])
        self.assertTrue(AuditLog.objects.filter(action="ops_action_evaluated", details__outcome="improved").exists())

    def test_automatic_actions_are_off_unless_enabled(self):
        with override_settings(OPS_AUTO_MITIGATION=False, OPS_CONFIRMATIONS=1):
            service.run_diagnostics(snapshot=self.bad, use_ai=False)
        self.assertEqual(actions.active(), [])


# ------------------------------------------------------------------ cache telemetry, correctness and single-flight
@override_settings(CACHES=LOCMEM)
class CacheBehaviourTests(TestCase):
    def setUp(self):
        cache.clear()
        cache_utils.reset_stats()
        self.addCleanup(cache.clear)

    def test_hits_and_misses_are_counted_and_the_producer_runs_once(self):
        calls = []
        producer = lambda: calls.append(1) or {"v": 1}      # noqa: E731
        for _ in range(4):
            cache_utils.cached("analytics_perf", ["k"], 60, producer)
        self.assertEqual(len(calls), 1)
        self.assertEqual(cache_utils.stats()["analytics_perf"], {"hits": 3, "misses": 1, "hit_rate": 0.75})

    def test_different_keys_never_share_values(self):
        a = cache_utils.cached("analytics_perf", ["admin", "2026"], 60, lambda: "A")
        b = cache_utils.cached("analytics_perf", ["staff", "2026"], 60, lambda: "B")
        self.assertEqual((a, b), ("A", "B"))

    def test_invalidation_bumps_the_generation(self):
        cache_utils.cached("analytics_perf", ["k"], 60, lambda: "old")
        cache_utils.invalidate_reports()
        self.assertEqual(cache_utils.cached("analytics_perf", ["k"], 60, lambda: "new"), "new")

    def test_a_broken_cache_falls_back_to_computing(self):
        with mock.patch.object(cache_utils, "cache") as broken:
            broken.get.side_effect = RuntimeError("down")
            self.assertEqual(cache_utils.cached("analytics_perf", ["k"], 60, lambda: "fresh"), "fresh")

    def test_concurrent_misses_compute_only_once(self):
        calls, gate = [], threading.Event()

        def slow():
            calls.append(1)
            gate.wait(2)
            return "v"

        results = []
        threads = [threading.Thread(target=lambda: results.append(cache_utils.cached("analytics_docs", ["same"], 60, slow))) for _ in range(5)]
        for t in threads:
            t.start()
        time.sleep(0.3)
        gate.set()
        for t in threads:
            t.join(5)
        self.assertEqual(results, ["v"] * 5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(cache_utils._inflight, {})                # no leaked locks

    def test_the_lock_is_released_when_the_producer_fails(self):
        with self.assertRaises(ValueError):
            cache_utils.cached("analytics_docs", ["boom"], 60, lambda: (_ for _ in ()).throw(ValueError("x")))
        self.assertEqual(cache_utils.cached("analytics_docs", ["boom"], 60, lambda: "ok"), "ok")
        self.assertEqual(cache_utils._inflight, {})


# ------------------------------------------------------------------ inventory
class InventoryTests(TestCase):
    def test_inventory_lists_routes_with_their_class(self):
        inv = inventory.build()
        by_name = {r["name"]: r for r in inv["routes"]}
        self.assertEqual(by_name["healthz"]["class"], "critical")
        self.assertEqual(by_name["performance"]["class"], "heavy")
        self.assertEqual(inv["unclassified_routes"], [])
        self.assertIn("ops_inventory", inv["management_commands"])
        self.assertIn("django", inv["dependencies"])

    def test_diff_reports_added_and_removed_items(self):
        base = {"routes": [{"name": "a"}, {"name": "b"}], "models": ["m1"], "dependencies": ["django"]}
        cur = {"routes": [{"name": "b"}, {"name": "c"}], "models": ["m1"], "dependencies": ["django", "requests"]}
        d = inventory.diff(base, cur)
        self.assertEqual(d["routes"], {"added": ["c"], "removed": ["a"]})
        self.assertEqual(d["dependencies"]["added"], ["requests"])
        self.assertNotIn("models", d)

    def test_check_fails_on_unclassified_routes_or_drift_and_passes_when_clean(self):
        out = StringIO()
        call_command("ops_inventory", "--check", stdout=out)           # no baseline file yet -> only classification is checked
        clean = inventory.build()
        with mock.patch.object(inventory, "load_baseline", return_value={**clean, "routes": clean["routes"][:-1]}):
            with self.assertRaises(CommandError):
                call_command("ops_inventory", "--check", stdout=StringIO())
        dirty = {**clean, "unclassified_routes": ["brand_new_page"]}
        with mock.patch.object(inventory, "build", return_value=dirty):
            with self.assertRaises(CommandError):
                call_command("ops_inventory", "--check", stdout=StringIO())
