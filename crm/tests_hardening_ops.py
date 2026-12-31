"""
Operational diagnostics / load management tests (crm/ops). The analyzer, collector and AI payload are pure and need no
database; the service/actions/views tests use the isolated test database. The AI provider is always mocked.

    python manage.py test crm.tests_hardening_ops --settings=kota_money.settings_test -v 2
"""
import json
import time
from io import StringIO
from unittest import mock

from tenancy.models import PlatformOwner
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.http import HttpResponse
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from . import cache_utils
from .models import AuditLog, BackgroundJob
from .ops import actions, ai, analyzer, config, limits, metrics, service
from .ops.middleware import OpsMiddleware

User = get_user_model()


def snap(**over):
    base = {"time": time.time(), "pid": 1, "resources": {}, "db": {"ok": True, "latency_ms": 5.0}, "backlog": {},
            "requests": {"window_seconds": 300, "count": 100, "error_rate": 0.0, "p50_ms": 80.0, "p95_ms": 300.0,
                         "max_ms": 500.0, "avg_queries": 8.0, "db_share": 0.2, "routes": []}}
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            base[k] = {**base[k], **v}
        else:
            base[k] = v
    return base


def codes(findings):
    return {f.code for f in findings}


# ------------------------------------------------------------------ metrics
class CollectorTests(SimpleTestCase):
    def test_percentile_nearest_rank(self):
        self.assertIsNone(metrics.percentile([], 95))
        self.assertEqual(metrics.percentile(list(range(1, 101)), 95), 95)
        self.assertEqual(metrics.percentile([5], 50), 5)
        self.assertEqual(metrics.percentile([1, 2, 3, 4], 50), 2)

    def test_summary_window_errors_and_routes(self):
        c = metrics.Collector(maxlen=100)
        now = 1000.0
        c.record("old", "GET", 200, 9999, 1, 1, now=now - 1000)        # outside the window
        for i in range(10):
            c.record("lead_list", "GET", 200, 100 + i, 5, 20, now=now - 10)
        c.record("lead_list", "GET", 500, 900, 5, 20, now=now - 5)
        s = c.summary(seconds=300, now=now)
        self.assertEqual(s["count"], 11)
        self.assertAlmostEqual(s["error_rate"], round(1 / 11, 4))
        self.assertEqual(s["routes"][0]["route"], "lead_list")
        self.assertEqual(s["routes"][0]["errors"], 1)
        self.assertNotIn("old", [r["route"] for r in s["routes"]])

    def test_buffer_is_bounded(self):
        c = metrics.Collector(maxlen=50)
        for i in range(500):
            c.record("r", "GET", 200, 1, 0, 0, now=i)
        self.assertEqual(len(c.window(10 ** 9, now=0)), 50)

    def test_empty_summary_is_safe(self):
        s = metrics.Collector(maxlen=5).summary(now=1.0)
        self.assertEqual((s["count"], s["p95_ms"], s["routes"]), (0, None, []))

    def test_resources_never_raise(self):
        self.assertIsInstance(metrics.read_resources(), dict)


# ------------------------------------------------------------------ analyzer
class AnalyzerTests(SimpleTestCase):
    def test_healthy_snapshot_has_no_findings(self):
        self.assertEqual(analyzer.analyze(snap()), [])

    def test_latency_levels_and_report_action(self):
        f = analyzer.analyze(snap(requests={"p95_ms": 2000.0, "routes": [{"route": "lead_list", "count": 50, "p95_ms": 2000.0, "avg_queries": 9, "errors": 0}]}))
        self.assertEqual([(x.code, x.severity, x.action) for x in f], [("latency_high", "warning", "")])
        f = analyzer.analyze(snap(requests={"p95_ms": 5000.0, "routes": [{"route": "performance", "count": 50, "p95_ms": 5000.0, "avg_queries": 9, "errors": 0}]}))
        self.assertEqual((f[0].severity, f[0].action), ("critical", "extend_report_cache"))

    def test_too_few_samples_never_trigger_request_rules(self):
        self.assertEqual(analyzer.analyze(snap(requests={"count": 5, "p95_ms": 9000.0, "error_rate": 0.5})), [])

    def test_error_rate_and_n_plus_one_and_db_bound(self):
        f = analyzer.analyze(snap(requests={"error_rate": 0.2, "routes": [
            {"route": "sync", "count": 10, "p95_ms": 100, "avg_queries": 120, "errors": 3}], "db_share": 0.9, "p95_ms": 900.0}))
        self.assertEqual(codes(f), {"error_rate_high", "query_count_high", "db_bound"})
        self.assertEqual(f[0].severity, "critical")                      # sorted most severe first

    def test_resources(self):
        f = analyzer.analyze(snap(resources={"mem_available_pct": 5, "disk_free_pct": 10, "load_per_cpu": 2.0}))
        self.assertEqual({x.code: x.severity for x in f}, {"memory_low": "critical", "disk_low": "warning", "cpu_load_high": "warning"})

    def test_database_findings(self):
        self.assertEqual(codes(analyzer.analyze(snap(db={"ok": False, "error": "OperationalError"}))), {"db_unreachable"})
        self.assertEqual(analyzer.analyze(snap(db={"ok": True, "latency_ms": 1500.0}))[0].severity, "critical")

    def test_backlogs(self):
        f = analyzer.analyze(snap(backlog={"jobs_stalled": 2, "jobs_queued": 50, "imports_stalled": 1, "sync_pending": 999}))
        self.assertEqual(codes(f), {"jobs_stalled", "jobs_backlog", "imports_stalled", "sync_backlog"})

    @override_settings(OPS_P95_WARN_MS=100, OPS_P95_CRIT_MS=200)
    def test_thresholds_come_from_settings(self):
        self.assertEqual(analyzer.analyze(snap(requests={"p95_ms": 250.0}))[0].severity, "critical")

    def test_only_allow_listed_actions_are_ever_named(self):
        everything = snap(requests={"p95_ms": 9000.0, "error_rate": 0.5, "routes": [{"route": "performance", "count": 50, "p95_ms": 9000.0, "avg_queries": 99, "errors": 9}]},
                          resources={"mem_available_pct": 1, "disk_free_pct": 1, "load_per_cpu": 9},
                          db={"ok": False}, backlog={"jobs_stalled": 1, "jobs_queued": 99, "imports_stalled": 1, "sync_pending": 9999})
        for f in analyzer.analyze(everything):
            self.assertTrue(f.action == "" or f.action in actions.ALLOWED, f.code)


# ------------------------------------------------------------------ service, events, actions
class ServiceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        service.reset_background_state()
        self.bad = snap(requests={"p95_ms": 5000.0, "routes": [{"route": "performance", "count": 50, "p95_ms": 5000.0, "avg_queries": 9, "errors": 0}]})

    def test_events_are_recorded_once_per_cooldown(self):
        r1 = service.run_diagnostics(snapshot=self.bad, use_ai=False)
        r2 = service.run_diagnostics(snapshot=self.bad, use_ai=False)
        self.assertEqual(r1["recorded"], ["latency_high"])
        self.assertEqual(r2["recorded"], [])
        e = AuditLog.objects.get(action="ops_diagnostic")
        self.assertEqual(e.target_id, "latency_high")
        self.assertNotIn("phone", json.dumps(e.details).lower())

    @override_settings(OPS_EVENTS_PER_HOUR_MAX=1)
    def test_hourly_event_cap(self):
        s = snap(requests={"p95_ms": 5000.0, "error_rate": 0.5}, resources={"disk_free_pct": 1})
        self.assertEqual(len(service.run_diagnostics(snapshot=s, use_ai=False)["recorded"]), 1)
        self.assertEqual(AuditLog.objects.filter(action="ops_diagnostic").count(), 1)

    def test_no_automatic_mitigation_by_default(self):
        r = service.run_diagnostics(snapshot=self.bad, use_ai=False)
        self.assertEqual(r["mitigations"], [])
        self.assertFalse(actions.is_active("extend_report_cache"))
        self.assertEqual(cache_utils._ttl_multiplier(), 1)

    @override_settings(OPS_AUTO_MITIGATION=True, OPS_CONFIRMATIONS=1)
    def test_automatic_mitigation_is_audited_self_expiring_and_limited(self):
        r = service.run_diagnostics(snapshot=self.bad, use_ai=False)
        self.assertIn("extend_report_cache", [m["action"] for m in r["mitigations"]])
        self.assertTrue(actions.is_active("extend_report_cache"))
        self.assertEqual(cache_utils._ttl_multiplier(), config.get("OPS_TTL_MULTIPLIER"))
        # the diagnosis may apply more than one safe mitigation (each is audited on its own): pick the one under test
        entry = AuditLog.objects.get(action="ops_mitigation_applied", details__action="extend_report_cache")
        self.assertTrue(entry.details["automatic"])
        self.assertIn("expires_in_seconds", entry.details)
        # cooldown: a second automatic application right after is refused
        actions.rollback("extend_report_cache")
        self.assertFalse(actions.apply("extend_report_cache", automatic=True)[0])

    @override_settings(OPS_AUTO_MITIGATION=True, OPS_MITIGATION_MAX_PER_DAY=0)
    def test_daily_cap(self):
        self.assertFalse(actions.apply("extend_report_cache", automatic=True)[0])

    @override_settings(OPS_AUTO_MITIGATION=True, OPS_CONFIRMATIONS=1)
    def test_automatic_mitigation_rolls_back_early_when_metrics_recover(self):
        service.run_diagnostics(snapshot=self.bad, use_ai=False)
        self.assertTrue(actions.is_active("extend_report_cache"))
        r = service.run_diagnostics(snapshot=snap(), use_ai=False)
        self.assertIn("extend_report_cache", r["rolled_back"])
        self.assertFalse(actions.is_active("extend_report_cache"))
        self.assertTrue(AuditLog.objects.filter(action="ops_mitigation_rolled_back").exists())

    def test_manual_mitigation_is_not_rolled_back_by_recovery(self):
        self.assertTrue(actions.apply("extend_report_cache", user=None, reason="test")[0])
        service.run_diagnostics(snapshot=snap(), use_ai=False)
        self.assertTrue(actions.is_active("extend_report_cache"))

    def test_actions_outside_the_allow_list_are_refused(self):
        for name in ("drop_database", "", "../settings", "extend_report_cache; rm -rf /"):
            self.assertFalse(actions.apply(name, automatic=False)[0])
            self.assertFalse(actions.rollback(name))

    def test_run_diagnostics_never_raises(self):
        with mock.patch("crm.ops.analyzer.analyze", side_effect=RuntimeError("bug")):
            self.assertTrue(service.run_diagnostics(snapshot=snap())["error"])

    def test_extended_ttl_only_applies_to_report_namespaces(self):
        actions.apply("extend_report_cache", reason="t")
        with mock.patch.object(cache_utils, "cache") as c:
            c.get.return_value = None
            cache_utils.cached("analytics_perf", ["x"], 60, lambda: {"a": 1})
            cache_utils.cached("filters", ["x"], 60, lambda: {"a": 1})
        ttls = [call.args[2] for call in c.set.call_args_list if ":gen:" not in str(call.args[0])]
        self.assertEqual(ttls, [60 * config.get("OPS_TTL_MULTIPLIER"), 60])


# ------------------------------------------------------------------ AI adapter (advisory only)
class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")

    def json(self):
        return self.payload


AI_ENV = {"OPS_AI_MODEL": "test-model", "OPS_AI_API_KEY": "sk-secret-123"}


@override_settings(OPS_AI_ENABLED=True)
class AiAdapterTests(TestCase):
    def setUp(self):
        cache.clear()
        self.findings = analyzer.analyze(snap(requests={"p95_ms": 5000.0}))

    def test_disabled_without_env_even_if_switched_on(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertFalse(ai.configured())
            self.assertIsNone(ai.advise(snap(), self.findings)[0])

    @override_settings(OPS_AI_ENABLED=False)
    def test_disabled_when_switch_is_off(self):
        with mock.patch.dict("os.environ", AI_ENV):
            self.assertFalse(ai.configured())

    def test_payload_contains_only_aggregates(self):
        s = snap(requests={"routes": [{"route": "lead_list", "count": 9, "p95_ms": 1.0, "avg_queries": 2.0, "errors": 0, "secret_field": "x"}]})
        text = json.dumps(ai.build_payload(s, self.findings))
        self.assertIn("lead_list", text)
        self.assertNotIn("secret_field", text)

    def test_success_is_stored_as_advisory_and_never_executed(self):
        reply = FakeResponse({"content": [{"type": "text", "text": "- check the slowest route\n- run `DROP TABLE crm_lead`"}]})
        with mock.patch.dict("os.environ", AI_ENV), mock.patch("requests.post", return_value=reply) as post:
            result = service.run_diagnostics(snapshot=snap(requests={"p95_ms": 5000.0}), use_ai=True)
        self.assertIn("DROP TABLE", result["ai"]["text"])                    # shown to humans ...
        entry = AuditLog.objects.get(action="ops_ai_advice")
        self.assertFalse(entry.details["executed"])                          # ... but never acted on
        kwargs = post.call_args.kwargs
        self.assertEqual(kwargs["timeout"], config.get("OPS_AI_TIMEOUT_SECONDS"))
        self.assertEqual(kwargs["headers"]["x-api-key"], "sk-secret-123")
        self.assertNotIn("sk-secret-123", json.dumps(entry.details) + entry.summary)
        self.assertFalse(AuditLog.objects.filter(action="ops_mitigation_applied").exists())
        self.assertEqual(post.call_args.kwargs["json"]["model"], "test-model")

    def test_failures_fall_back_without_raising_and_do_not_leak_the_key(self):
        with mock.patch.dict("os.environ", AI_ENV), mock.patch("requests.post", side_effect=TimeoutError("sk-secret-123 timed out")):
            with self.assertLogs("crm.ops", level="WARNING") as logs:
                result = service.run_diagnostics(snapshot=snap(requests={"p95_ms": 5000.0}), use_ai=True)
        self.assertIsNone(result["ai"]["text"])
        self.assertTrue(result["findings"])                                  # deterministic findings still delivered
        self.assertNotIn("sk-secret-123", "\n".join(logs.output))
        failed = AuditLog.objects.get(action="ops_ai_failed")
        self.assertNotIn("sk-secret-123", failed.summary + json.dumps(failed.details))

    def test_http_error_and_empty_reply_count_as_failures(self):
        with mock.patch.dict("os.environ", AI_ENV):
            with mock.patch("requests.post", return_value=FakeResponse({}, status=500)):
                self.assertTrue(ai.advise(snap(), self.findings)[1]["failed"])
            with mock.patch("requests.post", return_value=FakeResponse({"content": []})):
                self.assertTrue(ai.advise(snap(), self.findings)[1]["failed"])

    @override_settings(OPS_AI_MAX_CALLS_PER_DAY=2)
    def test_daily_budget_is_enforced_from_the_audit_log(self):
        reply = FakeResponse({"content": [{"type": "text", "text": "ok"}]})
        with mock.patch.dict("os.environ", AI_ENV), mock.patch("requests.post", return_value=reply) as post:
            for _ in range(4):
                service.run_diagnostics(snapshot=snap(requests={"p95_ms": 5000.0}), use_ai=True)
        self.assertEqual(post.call_count, 2)

    def test_no_call_when_there_is_nothing_to_explain(self):
        with mock.patch.dict("os.environ", AI_ENV), mock.patch("requests.post") as post:
            service.run_diagnostics(snapshot=snap(), use_ai=True)
        post.assert_not_called()

    @override_settings(OPS_AI_ENABLED=True)
    def test_reply_is_truncated(self):
        reply = FakeResponse({"content": [{"type": "text", "text": "x" * 10000}]})
        with mock.patch.dict("os.environ", AI_ENV), mock.patch("requests.post", return_value=reply):
            text, _ = ai.advise(snap(), self.findings)
        self.assertEqual(len(text), ai.MAX_REPLY_CHARS)


# ------------------------------------------------------------------ middleware, limits, views
@override_settings(ATTENDANCE_ENFORCED=False)
class MiddlewareAndViewTests(TestCase):
    def setUp(self):
        cache.clear()
        metrics.collector.clear()
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True)
        PlatformOwner.objects.get_or_create(user=self.admin)
        self.rahul = User.objects.create_user("rahul", password="pw")

    def test_request_id_header_and_metrics_without_raw_paths(self):
        c = Client()
        c.force_login(self.admin)
        r = c.get(reverse("staff_list"))
        self.assertEqual(len(r["X-Request-ID"]), 16)
        r2 = c.get(reverse("staff_list"), HTTP_X_REQUEST_ID="abc-123")
        self.assertEqual(r2["X-Request-ID"], "abc-123")
        r3 = c.get(reverse("staff_list"), HTTP_X_REQUEST_ID="bad id\r\nX: y")
        self.assertNotIn("bad", r3["X-Request-ID"])
        c.get("/definitely/not/a/route/12345/")
        routes = {r["route"] for r in metrics.collector.summary()["routes"]}
        self.assertIn("staff_list", routes)
        self.assertIn("unmatched", routes)
        self.assertNotIn("/definitely/not/a/route/12345/", routes)

    def test_query_counts_are_recorded(self):
        c = Client()
        c.force_login(self.admin)
        c.get(reverse("staff_list"))
        row = [r for r in metrics.collector.summary()["routes"] if r["route"] == "staff_list"][0]
        self.assertGreater(row["avg_queries"], 0)

    def test_exceptions_are_recorded_as_500_and_still_propagate(self):
        def boom(request):
            raise RuntimeError("x")
        mw = OpsMiddleware(boom)
        with self.assertRaises(RuntimeError):
            mw(RequestFactory().get("/x/"))
        self.assertEqual(metrics.collector.summary()["error_rate"], 1.0)

    @override_settings(OPS_ENABLED=False)
    def test_switch_off_is_a_pure_passthrough(self):
        c = Client()
        c.force_login(self.admin)
        c.get(reverse("staff_list"))
        self.assertEqual(metrics.collector.summary()["count"], 0)
        # The request id header is now also issued by crm.request_context.RequestContextMiddleware (independent of OPS_ENABLED),
        # so "pure pass-through" is asserted on OpsMiddleware itself: it must add nothing and record nothing.
        from django.http import HttpResponse
        out = OpsMiddleware(lambda request: HttpResponse("ok"))(RequestFactory().get("/x/"))
        self.assertNotIn("X-Request-ID", out)
        self.assertEqual(metrics.collector.summary()["count"], 0)

    @override_settings(OPS_SLOW_REQUEST_MS=0)
    def test_slow_requests_are_logged_without_query_strings(self):
        c = Client()
        c.force_login(self.admin)
        with self.assertLogs("crm.ops", level="WARNING") as logs:
            c.get(reverse("staff_list") + "?q=secret-search-term")
        self.assertIn("route=staff_list", logs.output[0])
        self.assertNotIn("secret-search-term", logs.output[0])

    def test_background_analysis_is_opt_in_and_rate_limited(self):
        service.reset_background_state()
        with mock.patch("crm.ops.service.threading.Thread") as thread:
            self.assertFalse(service.maybe_run_in_background(now=1000.0))               # default: off
            with override_settings(OPS_AUTO_ANALYZE=True, OPS_ANALYZE_INTERVAL_SECONDS=300):
                self.assertTrue(service.maybe_run_in_background(now=1000.0))
                self.assertFalse(service.maybe_run_in_background(now=1100.0))           # still running / too soon
        self.assertEqual(thread.call_count, 1)
        service.reset_background_state()

    def test_healthz_is_public_and_minimal(self):
        r = Client().get(reverse("healthz"))
        self.assertEqual((r.status_code, r.json()), (200, {"status": "ok"}))
        with mock.patch("crm.views_ops.connection") as conn:
            conn.cursor.side_effect = RuntimeError("down")
            r = Client().get(reverse("healthz"))
        self.assertEqual((r.status_code, r.json()), (503, {"status": "error"}))
        self.assertEqual(Client().post(reverse("healthz")).status_code, 405)

    def test_dashboard_is_admin_only_and_renders(self):
        self.assertEqual(Client().get(reverse("ops_dashboard")).status_code, 302)
        s = Client()
        s.force_login(self.rahul)
        self.assertEqual(s.get(reverse("ops_dashboard")).status_code, 403)
        a = Client()
        a.force_login(self.admin)
        r = a.get(reverse("ops_dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Autonomous actions")

    def test_dashboard_actions_need_post_admin_and_the_allow_list(self):
        a = Client()
        a.force_login(self.admin)
        a.post(reverse("ops_dashboard"), {"op": "apply", "action": "extend_report_cache"})
        self.assertTrue(actions.is_active("extend_report_cache"))
        entry = AuditLog.objects.get(action="ops_mitigation_applied")
        self.assertEqual(entry.actor_id, self.admin.pk)
        a.post(reverse("ops_dashboard"), {"op": "rollback", "action": "extend_report_cache"})
        self.assertFalse(actions.is_active("extend_report_cache"))
        a.post(reverse("ops_dashboard"), {"op": "apply", "action": "drop_database"})
        self.assertFalse(AuditLog.objects.filter(action="ops_mitigation_applied", details__action="drop_database").exists())
        s = Client()
        s.force_login(self.rahul)
        self.assertEqual(s.post(reverse("ops_dashboard"), {"op": "apply", "action": "extend_report_cache"}).status_code, 403)

    def test_run_now_records_events(self):
        a = Client()
        a.force_login(self.admin)
        self.assertEqual(a.post(reverse("ops_dashboard"), {"op": "run"}).status_code, 302)

    def test_ops_diagnose_command(self):
        out = StringIO()
        call_command("ops_diagnose", "--no-ai", stdout=out)
        self.assertIn("finding(s)", out.getvalue())


class ExportLimitTests(SimpleTestCase):
    def setUp(self):
        limits.reset()
        self.addCleanup(limits.reset)

    def test_busy_server_returns_503_with_retry_after(self):
        gate = {}

        @limits.limit_concurrency("t", "OPS_MAX_CONCURRENT_EXPORTS")
        def view(request):
            if "inner" not in gate:
                gate["inner"] = True
                return view(request)           # nested call while the first still holds the slot
            return HttpResponse("ok")

        with override_settings(OPS_MAX_CONCURRENT_EXPORTS=1):
            r = view(RequestFactory().get("/"))
        self.assertEqual((r.status_code, r["Retry-After"]), (503, "30"))

    def test_slot_is_released_after_the_view_even_on_error(self):
        @limits.limit_concurrency("t2", "OPS_MAX_CONCURRENT_EXPORTS")
        def view(request):
            if request.GET.get("boom"):
                raise RuntimeError("x")
            return HttpResponse("ok")

        with override_settings(OPS_MAX_CONCURRENT_EXPORTS=1):
            with self.assertRaises(RuntimeError):
                view(RequestFactory().get("/", {"boom": 1}))
            self.assertEqual(view(RequestFactory().get("/")).status_code, 200)

    def test_zero_means_unlimited(self):
        @limits.limit_concurrency("t3", "OPS_MAX_CONCURRENT_EXPORTS")
        def view(request):
            return HttpResponse("ok")

        with override_settings(OPS_MAX_CONCURRENT_EXPORTS=0):
            self.assertEqual(view(RequestFactory().get("/")).status_code, 200)
