"""
Reliability manager tests: shared persistent coordination, hysteresis, kill switch, circuit breaker / retry budget /
jitter, lead-sync resilience, deferred export queue, gradual recovery and overload scenarios.

    python manage.py test crm.tests_reliability --settings=kota_money.settings_test -v 2

Written alongside the implementation; NOT executed by the author (no Django in the authoring sandbox). Multi-instance
behaviour is simulated by clearing the per-process memo (`shared.reset_local()`) and resetting per-process counters -
the shared state itself always goes through the (test) database. Real concurrency is covered only by the thread test.
"""
import datetime
import threading
import time
from io import StringIO
from unittest import mock

import requests
from tenancy.models import PlatformOwner
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import deferred, jobs, lead_sync, n8n_integration, resilience, services
from .models import AuditLog, BackgroundJob, Lead, LeadSyncEvent
from .ops import actions, analyzer, config, hysteresis, metrics, policy, service, shared, workload
from .settings_store import set_setting
from .tests_hardening_ops import snap
from .tests_lead_sync import FakeSheet, LeadSyncBase

User = get_user_model()
SHED = "defer_heavy_requests"


def fresh():
    cache.clear()                                    # the policy is cached per process (60 s); tests must not share it
    shared.reset_local()
    workload.reset()
    resilience.reset_latency()


# ------------------------------------------------------------------ shared persistent store
class SharedStoreTests(TestCase):
    def setUp(self):
        fresh()

    def test_roundtrip_expiry_and_delete(self):
        self.assertIsNone(shared.read("x"))
        shared.write("x", {"a": 1, "until": time.time() + 100})
        self.assertEqual(shared.read("x")["a"], 1)
        self.assertIsNone(shared.read("x", now=time.time() + 200))                             # expired -> absent
        self.assertEqual(shared.read("x", now=time.time() + 200, include_expired=True)["a"], 1)
        shared.delete("x")
        self.assertIsNone(shared.read("x"))

    def test_add_is_a_single_winner_claim_that_can_be_won_again_after_expiry(self):
        t0 = 1_000_000.0
        self.assertTrue(shared.add("claim", 60, now=t0))
        self.assertFalse(shared.add("claim", 60, now=t0 + 10))          # another instance, same window
        self.assertFalse(shared.add("claim", 60, now=t0 + 59))
        self.assertTrue(shared.add("claim", 60, now=t0 + 61))           # expired: compare-and-swap succeeds
        self.assertFalse(shared.add("claim", 60, now=t0 + 62))

    def test_state_written_by_one_instance_is_seen_by_another(self):
        shared.write("flag:demo", {"origin": "auto", "until": time.time() + 100})
        shared.reset_local()                                             # "another process": empty memo, same database
        self.assertEqual(shared.read("flag:demo")["origin"], "auto")

    @override_settings(OPS_SHARED_CACHE_SECONDS=5)
    def test_reads_are_memoised_per_process_for_a_few_seconds(self):
        shared.write("m", {"v": 1})
        shared.reset_local()
        self.assertEqual(shared.read("m", now=100.0)["v"], 1)
        with mock.patch.object(shared, "_model", side_effect=RuntimeError("db gone")):
            self.assertEqual(shared.read("m", now=102.0)["v"], 1)        # served from the memo, no DB access
            self.assertIsNone(shared.read("m", now=110.0))               # memo expired -> re-read -> fail safe None

    def test_window_counter(self):
        t0 = 600.0 * 1000
        self.assertEqual([shared.incr_window("c", 60, now=t0 + i) for i in range(3)], [1, 2, 3])
        self.assertEqual(shared.incr_window("c", 60, now=t0 + 61), 1)    # next window starts again

    def test_everything_fails_safe_when_the_database_is_down(self):
        with mock.patch.object(shared, "_model", side_effect=RuntimeError("db gone")):
            self.assertIsNone(shared.read("x"))
            self.assertFalse(shared.write("x", {"a": 1}))
            self.assertFalse(shared.add("x", 10))
            self.assertEqual(shared.incr_window("x", 60), 0)
            self.assertFalse(shared.delete("x"))
            self.assertFalse(actions.is_active(SHED))
            self.assertIsNone(actions.shed_state())
            self.assertTrue(resilience.before_call("n8n").allowed)


class SharedConcurrencyTests(TransactionTestCase):
    def test_at_most_one_of_many_simultaneous_claimants_wins(self):
        from django.db import connection

        shared.reset_local()
        wins, barrier = [], threading.Barrier(6)

        def worker():
            try:
                barrier.wait(5)
                wins.append(shared.add("race", 120))
            finally:
                connection.close()

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertLessEqual(wins.count(True), 1)          # never two winners (SQLite may refuse some writers: also fine)


# ------------------------------------------------------------------ hysteresis (warning / critical / recovery)
class HysteresisTests(SimpleTestCase):
    def test_pure_transitions_high_is_bad(self):
        n = hysteresis.next_level
        self.assertEqual(n(None, 1000, 1500, 4000), "ok")
        self.assertEqual(n("ok", 1600, 1500, 4000), "warning")
        self.assertEqual(n("warning", 4100, 1500, 4000), "critical")
        self.assertEqual(n("critical", 3500, 1500, 4000), "critical")     # below the limit but above the recovery threshold
        self.assertEqual(n("critical", 3000, 1500, 4000), "warning")
        self.assertEqual(n("warning", 1300, 1500, 4000), "warning")
        self.assertEqual(n("warning", 1100, 1500, 4000), "ok")

    def test_pure_transitions_low_is_bad(self):
        n = hysteresis.next_level
        self.assertEqual(n("ok", 14, 15, 7, low_is_bad=True), "warning")
        self.assertEqual(n("warning", 6, 15, 7, low_is_bad=True), "critical")
        self.assertEqual(n("critical", 8, 15, 7, low_is_bad=True), "critical")
        self.assertEqual(n("critical", 9, 15, 7, low_is_bad=True), "warning")
        self.assertEqual(n("warning", 17, 15, 7, low_is_bad=True), "warning")
        self.assertEqual(n("warning", 19, 15, 7, low_is_bad=True), "ok")

    def test_a_value_hovering_around_the_limit_never_flaps(self):
        level, flips = "ok", 0
        for v in [1490, 1510, 1490, 1510, 1480, 1520, 1300, 1500, 1250, 1490]:
            new = hysteresis.next_level(level, v, 1500, 4000)
            flips += new != level
            level = new
        self.assertEqual(flips, 1)                                          # up once, and it stays up

    def test_missing_value_keeps_the_previous_level(self):
        self.assertEqual(hysteresis.next_level("critical", None, 1, 2), "critical")

    def test_analyzer_uses_the_previous_level_from_the_snapshot(self):
        base = {"requests": {"p95_ms": 1300.0}}
        self.assertEqual(analyzer.analyze(snap(**base)), [])                                      # no history: plain thresholds
        held = analyzer.analyze(snap(**base, prev_levels={"p95_ms": "warning"}))
        self.assertEqual([f.code for f in held], ["latency_high"])                                # still "warning" until < 1200
        cleared = analyzer.analyze(snap(requests={"p95_ms": 1100.0}, prev_levels={"p95_ms": "warning"}))
        self.assertEqual(cleared, [])
        crit = analyzer.analyze(snap(requests={"p95_ms": 3500.0}, prev_levels={"p95_ms": "critical"}))
        self.assertEqual(crit[0].severity, "critical")

    def test_memory_and_disk_recover_only_above_their_recovery_levels(self):
        f = analyzer.analyze(snap(resources={"mem_available_pct": 8.0}, prev_levels={"mem_available_pct": "critical"}))
        self.assertEqual(f[0].severity, "critical")
        f = analyzer.analyze(snap(resources={"mem_available_pct": 17.0}, prev_levels={"mem_available_pct": "warning"}))
        self.assertEqual(f[0].code, "memory_low")
        self.assertEqual(analyzer.analyze(snap(resources={"mem_available_pct": 30.0}, prev_levels={"mem_available_pct": "warning"})), [])

    def test_new_levels_are_reported_back_for_persistence(self):
        s = snap(requests={"p95_ms": 1600.0}, resources={"disk_free_pct": 50.0})
        analyzer.analyze(s)
        self.assertEqual(s["levels_out"]["p95_ms"], "warning")
        self.assertEqual(s["levels_out"]["disk_free_pct"], "ok")


class HysteresisPersistenceTests(TestCase):
    def setUp(self):
        fresh()

    def test_levels_survive_between_diagnostic_runs_and_instances(self):
        service.run_diagnostics(snapshot=snap(requests={"p95_ms": 1600.0}), use_ai=False)
        shared.reset_local()                                                 # a different instance runs the next analysis
        r = service.run_diagnostics(snapshot=snap(requests={"p95_ms": 1300.0}), use_ai=False)
        self.assertIn("latency_high", [f.code for f in r["findings"]])      # 1300 is between recovery (1200) and warn (1500)
        r = service.run_diagnostics(snapshot=snap(requests={"p95_ms": 1000.0}), use_ai=False)
        self.assertNotIn("latency_high", [f.code for f in r["findings"]])


# ------------------------------------------------------------------ kill switch
class KillSwitchTests(TestCase):
    def setUp(self):
        fresh()
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True)
        PlatformOwner.objects.get_or_create(user=self.admin)
        self.staff = User.objects.create_user("rahul", password="pw")
        self.bad = snap(requests={"p95_ms": 5000.0, "routes": [{"route": "performance", "count": 50, "p95_ms": 5000.0, "avg_queries": 9, "errors": 0}]})

    def test_shared_switch_toggles_and_is_audited(self):
        self.assertFalse(actions.kill_switch_on())
        actions.set_kill_switch(True, user=self.admin, reason="test")
        shared.reset_local()
        self.assertTrue(actions.kill_switch_on())
        actions.set_kill_switch(False, user=self.admin)
        self.assertFalse(actions.kill_switch_on())
        self.assertEqual(AuditLog.objects.filter(action="ops_kill_switch").count(), 2)

    @override_settings(OPS_KILL_SWITCH=True)
    def test_deployment_level_switch_cannot_be_cleared_from_the_app(self):
        actions.set_kill_switch(False, user=self.admin)
        self.assertTrue(actions.kill_switch_on())

    @override_settings(OPS_AUTO_MITIGATION=True, OPS_CONFIRMATIONS=1)
    def test_switch_stops_automatic_actions_but_findings_are_still_recorded(self):
        actions.set_kill_switch(True, user=self.admin)
        r = service.run_diagnostics(snapshot=self.bad, use_ai=False)
        self.assertEqual(r["mitigations"], [])
        self.assertEqual(actions.active(), [])
        self.assertIn("latency_high", r["recorded"])
        self.assertFalse(actions.apply("extend_report_cache", automatic=True)[0])

    def test_switch_makes_active_mitigations_inert_and_turning_it_off_restores_them(self):
        actions.apply(SHED, reason="test")
        self.assertTrue(actions.is_active(SHED))
        actions.set_kill_switch(True)
        self.assertFalse(actions.is_active(SHED))
        self.assertIsNone(actions.shed_state())
        self.assertEqual(actions.ttl_multiplier(), 1)
        actions.set_kill_switch(False)
        self.assertTrue(actions.is_active(SHED))

    @override_settings(ATTENDANCE_ENFORCED=False, OPS_ADMISSION_CONTROL=True)
    def test_switch_disables_request_deferral(self):
        actions.apply(SHED, reason="test")
        c = Client()
        c.force_login(self.admin)
        self.assertEqual(c.get(reverse("performance")).status_code, 503)    # pressure on: first heavy request deferred
        workload.reset()
        actions.set_kill_switch(True)
        self.assertEqual({c.get(reverse("performance")).status_code for _ in range(4)}, {200})

    @override_settings(OPS_CIRCUIT_BREAKER_ENABLED=True, OPS_RETRY_BUDGET_ENABLED=True, OPS_RETRY_BUDGET_PER_MINUTE=0)
    def test_switch_disables_breaker_and_retry_budget(self):
        shared.write("cb:n8n", {"state": "open", "opened": time.time(), "until": time.time() + 500, "open_count": 1})
        self.assertFalse(resilience.before_call("n8n").allowed)
        self.assertFalse(resilience.retry_allowed("n8n"))
        actions.set_kill_switch(True)
        self.assertTrue(resilience.before_call("n8n").allowed)
        self.assertTrue(resilience.retry_allowed("n8n"))

    @override_settings(OPS_AUTO_ANALYZE=True)
    def test_switch_stops_background_analysis_and_automatic_policy_changes(self):
        actions.set_kill_switch(True)
        service.reset_background_state()
        with mock.patch("crm.ops.service.threading.Thread") as thread:
            self.assertFalse(service.maybe_run_in_background(now=1000.0))
        thread.assert_not_called()
        self.assertEqual(policy.change({"ttl_multiplier": 6}, "x", automatic=True), (False, "kill switch"))
        self.assertTrue(policy.change({"ttl_multiplier": 6}, "x", automatic=False)[0])      # a human can still change it

    def test_command_and_dashboard(self):
        out = StringIO()
        call_command("ops_kill_switch", "on", "--reason", "drill", stdout=out)
        self.assertIn("ON", out.getvalue())
        self.assertTrue(actions.kill_switch_on())
        call_command("ops_kill_switch", "off", stdout=out)
        self.assertFalse(actions.kill_switch_on())
        with override_settings(ATTENDANCE_ENFORCED=False):
            c = Client()
            c.force_login(self.admin)
            c.post(reverse("ops_dashboard"), {"op": "kill_switch", "state": "on"})
            self.assertTrue(actions.kill_switch_on())
            self.assertContains(c.get(reverse("ops_dashboard")), "Kill switch is ON")
            s = Client()
            s.force_login(self.staff)
            self.assertEqual(s.post(reverse("ops_dashboard"), {"op": "kill_switch", "state": "off"}).status_code, 403)
            c.post(reverse("ops_dashboard"), {"op": "kill_switch", "state": "off"})
            self.assertFalse(actions.kill_switch_on())


# ------------------------------------------------------------------ circuit breaker, retry budget, jitter
@override_settings(OPS_CIRCUIT_BREAKER_ENABLED=True, OPS_RETRY_JITTER=0.0, OPS_CB_FAILURE_THRESHOLD=3, OPS_CB_OPEN_SECONDS=30,
                   OPS_CB_OPEN_MAX_SECONDS=100)
class CircuitBreakerTests(TestCase):
    def setUp(self):
        fresh()
        self.t0 = time.time()

    def fail(self, n=1, status=None, now=None):
        for _ in range(n):
            resilience.record_failure("n8n", status=status, exc=None if status else requests.exceptions.ConnectionError("x"), now=now)

    def test_opens_after_consecutive_infrastructure_failures(self):
        self.fail(2)
        self.assertTrue(resilience.before_call("n8n").allowed)
        self.fail(1)
        d = resilience.before_call("n8n")
        self.assertFalse(d.allowed)
        self.assertEqual(d.state, "open")
        self.assertTrue(AuditLog.objects.filter(action="ops_circuit_opened").exists())

    def test_client_errors_never_open_it_but_throttling_and_5xx_do(self):
        for status in (400, 401, 403, 404, 422):
            self.fail(5, status=status)
        self.assertTrue(resilience.before_call("n8n").allowed)
        for status in (408, 429, 500, 502, 503):
            self.assertTrue(resilience.infrastructure_failure(status=status))

    def test_a_success_resets_the_failure_count(self):
        self.fail(2)
        resilience.record_success("n8n")
        self.fail(2)
        self.assertTrue(resilience.before_call("n8n").allowed)

    def test_exactly_one_probe_after_the_open_period_then_close_on_success(self):
        self.fail(3, now=self.t0)
        until = shared.read("cb:n8n", include_expired=True)["until"]
        self.assertFalse(resilience.before_call("n8n", now=until - 1).allowed)
        probe = resilience.before_call("n8n", now=until + 1)
        self.assertTrue(probe.allowed and probe.probe)
        self.assertFalse(resilience.before_call("n8n", now=until + 2).allowed)       # a second caller/instance is refused
        resilience.record_success("n8n", now=until + 3)
        self.assertTrue(resilience.before_call("n8n", now=until + 4).allowed)
        self.assertTrue(AuditLog.objects.filter(action="ops_circuit_closed").exists())

    def test_peek_never_consumes_the_probe(self):
        self.fail(3, now=self.t0)
        until = shared.read("cb:n8n", include_expired=True)["until"]
        for _ in range(3):
            self.assertTrue(resilience.before_call("n8n", now=until + 1, peek=True).allowed)
        self.assertTrue(resilience.before_call("n8n", now=until + 1).probe)

    def test_a_failed_probe_reopens_for_longer_with_a_cap(self):
        self.fail(3, now=self.t0)
        durations = []
        for i in range(5):
            row = shared.read("cb:n8n", include_expired=True)
            durations.append(row["until"] - row["opened"])
            resilience.before_call("n8n", now=row["until"] + 1)                        # take the probe
            resilience.record_failure("n8n", exc=requests.exceptions.Timeout("t"), now=row["until"] + 2)
        self.assertEqual(durations[:3], [30, 60, 100])                               # 30 -> 60 -> capped at 100
        self.assertTrue(all(d <= 100 for d in durations))

    def test_stragglers_during_the_open_period_do_not_extend_it(self):
        self.fail(3, now=self.t0)
        before = shared.read("cb:n8n", include_expired=True)
        self.fail(5, now=self.t0 + 1)
        self.assertEqual(shared.read("cb:n8n", include_expired=True)["until"], before["until"])

    @override_settings(OPS_RETRY_JITTER=0.2)
    def test_open_period_is_jittered_within_bounds(self):
        seen = set()
        for _ in range(15):
            shared.delete("cb:n8n")
            self.fail(3, now=self.t0)
            row = shared.read("cb:n8n", include_expired=True)
            d = row["until"] - row["opened"]
            self.assertTrue(24 <= d <= 36, d)
            seen.add(round(d, 3))
        self.assertGreater(len(seen), 1)

    def test_state_is_shared_between_instances_and_survives_restarts(self):
        self.fail(3)
        shared.reset_local()
        self.assertFalse(resilience.before_call("n8n").allowed)

    def test_jitter_helper(self):
        for _ in range(200):
            self.assertTrue(80.0 <= resilience.jitter(100, 0.2) <= 120.0)
        self.assertEqual(resilience.jitter(100, 0), 100.0)

    def test_status_and_latency(self):
        for v in (0.1, 0.2, 0.3, 0.4, 6.0):
            resilience.record_latency("n8n", v)
        self.assertGreaterEqual(resilience.status()["n8n"]["p95_s"], 0.4)
        self.fail(3)
        self.assertEqual(resilience.status()["n8n"]["state"], "open")

    def test_disabled_breaker_is_a_pass_through(self):
        with override_settings(OPS_CIRCUIT_BREAKER_ENABLED=False):
            self.fail(10)
            self.assertTrue(resilience.before_call("n8n").allowed)

    def test_post_payload_stops_calling_n8n_while_open(self):
        payload = {"idempotency_key": "k"}
        with mock.patch("crm.n8n_integration.requests.post", side_effect=requests.exceptions.ConnectionError("down")) as post:
            for _ in range(3):
                with self.assertRaises(requests.exceptions.ConnectionError):
                    n8n_integration.post_payload("http://n8n.invalid/h", payload)
            with self.assertRaises(n8n_integration.CircuitOpenError):
                n8n_integration.post_payload("http://n8n.invalid/h", payload)
        self.assertEqual(post.call_count, 3)                                      # the 4th call never left the server

    def test_http_5xx_from_n8n_counts_but_a_400_does_not(self):
        def answer(status):
            resp = requests.Response()
            resp.status_code = status
            return resp
        with mock.patch("crm.n8n_integration.requests.post", side_effect=lambda *a, **k: answer(400)):
            for _ in range(5):
                with self.assertRaises(requests.exceptions.HTTPError):
                    n8n_integration.post_payload("http://n8n.invalid/h", {"idempotency_key": "k"})
        self.assertTrue(resilience.before_call("n8n").allowed)
        with mock.patch("crm.n8n_integration.requests.post", side_effect=lambda *a, **k: answer(503)):
            for _ in range(3):
                with self.assertRaises(requests.exceptions.HTTPError):
                    n8n_integration.post_payload("http://n8n.invalid/h", {"idempotency_key": "k"})
        self.assertFalse(resilience.before_call("n8n").allowed)


# ------------------------------------------------------------------ lead sync with the breaker / budget / jitter
@override_settings(OPS_CIRCUIT_BREAKER_ENABLED=True, OPS_RETRY_BUDGET_ENABLED=True, OPS_RETRY_BUDGET_PER_MINUTE=2,
                   OPS_RETRY_JITTER=0.0, OPS_CB_FAILURE_THRESHOLD=5, CRM_LEAD_SYNC_AUTODISPATCH=False)
class LeadSyncResilienceTests(LeadSyncBase):
    def setUp(self):
        super().setUp()
        fresh()

    def make_event(self, i, attempts=0):
        lead = Lead.objects.create(customer_name=f"Lead {i}", contact_number=f"90000000{i:02d}", assigned_to=self.staff)
        lead_sync.enqueue_lead_sync(lead, "created", force=True)
        ev = LeadSyncEvent.objects.get(lead=lead, status=LeadSyncEvent.PENDING)
        LeadSyncEvent.objects.filter(pk=ev.pk).update(attempts=attempts, next_attempt_at=timezone.now() - datetime.timedelta(seconds=5))
        return LeadSyncEvent.objects.get(pk=ev.pk)

    def open_breaker(self, seconds=300):
        now = time.time()
        shared.write("cb:n8n", {"state": "open", "opened": now, "until": now + seconds, "open_count": 1, "failures": 0})

    def test_an_open_breaker_keeps_events_queued_without_calls_or_attempts(self):
        events = [self.make_event(i) for i in range(4)]
        self.open_breaker()
        for _ in range(5):
            self.assertEqual(lead_sync.drain_due_events(min_interval=0), 0)
        self.assertEqual(self.sheet.calls, [])
        for ev in events:
            ev.refresh_from_db()
            self.assertEqual((ev.status, ev.attempts), (LeadSyncEvent.PENDING, 0))

    def test_processing_a_single_event_while_open_refunds_the_attempt_and_does_not_mark_the_lead_failed(self):
        ev = self.make_event(1)
        self.open_breaker(300)
        ok, error = lead_sync.process_event(ev)
        self.assertFalse(ok)
        self.assertIn("paused", error)
        ev.refresh_from_db()
        self.assertEqual((ev.status, ev.attempts), (LeadSyncEvent.PENDING, 0))
        self.assertGreaterEqual((ev.next_attempt_at - timezone.now()).total_seconds(), 290)    # waits for the pause (+ jitter)
        lead = Lead.objects.get(pk=ev.lead_id)
        self.assertNotEqual(lead.n8n_sync_status, Lead.N8N_SYNC_FAILED)
        self.assertEqual(self.sheet.calls, [])

    def test_an_outage_opens_the_breaker_and_the_rest_of_the_queue_is_protected(self):
        self.sheet.fail = True
        events = [self.make_event(i) for i in range(8)]
        for ev in events[:5]:
            lead_sync.process_event(ev)                                    # 5 real failures -> the breaker opens
        self.assertEqual(len(self.sheet.calls), 5)
        self.assertFalse(resilience.before_call("n8n").allowed)
        for ev in events[5:]:
            lead_sync.process_event(ev)
        self.assertEqual(len(self.sheet.calls), 5)                         # no 6th call: no retry storm
        for ev in events[5:]:
            ev.refresh_from_db()
            self.assertEqual((ev.status, ev.attempts), (LeadSyncEvent.PENDING, 0))   # their attempts were never consumed

    def test_after_the_pause_one_probe_goes_out_and_success_drains_everything(self):
        events = [self.make_event(i) for i in range(4)]
        shared.write("cb:n8n", {"state": "open", "opened": time.time() - 400, "until": time.time() - 1, "open_count": 1, "failures": 0})
        self.sheet.fail = False
        LeadSyncEvent.objects.update(next_attempt_at=timezone.now() - datetime.timedelta(seconds=5))
        handled = lead_sync.drain_due_events(min_interval=0)
        self.assertEqual(handled, 4)
        self.assertEqual(LeadSyncEvent.objects.filter(status=LeadSyncEvent.SUCCESS).count(), 4)
        self.assertTrue(resilience.before_call("n8n").allowed)
        self.assertEqual(len(self.sheet.rows), 4)

    def test_a_failed_probe_sends_only_one_request(self):
        for i in range(3):
            self.make_event(i)
        shared.write("cb:n8n", {"state": "open", "opened": time.time() - 400, "until": time.time() - 1, "open_count": 1, "failures": 0})
        self.sheet.fail = True
        lead_sync.drain_due_events(min_interval=0)
        self.assertEqual(len(self.sheet.calls), 1)                         # the probe; everything else stayed queued
        self.assertFalse(resilience.before_call("n8n").allowed)
        self.assertEqual(shared.read("cb:n8n", include_expired=True)["open_count"], 2)

    def test_retry_budget_limits_retries_but_not_first_attempts(self):
        retries = [self.make_event(i, attempts=1) for i in range(5)]
        fresh_events = [self.make_event(10 + i, attempts=0) for i in range(3)]
        lead_sync.drain_due_events(min_interval=0)
        sent = {c["json"]["lead_id"] for c in self.sheet.calls}
        self.assertEqual(len(sent), 5)                                     # 2 retries (budget) + 3 first attempts
        self.assertTrue({e.lead_id for e in fresh_events} <= sent)
        delivered_retries = [e for e in retries if e.lead_id in sent]
        self.assertEqual(len(delivered_retries), 2)
        for e in retries:
            if e.lead_id not in sent:
                e.refresh_from_db()
                self.assertEqual((e.status, e.attempts), (LeadSyncEvent.PENDING, 1))     # untouched, still queued

    def test_budget_is_shared_across_instances(self):
        for i in range(4):
            self.make_event(i, attempts=1)
        lead_sync.drain_due_events(min_interval=0)                         # "instance A" uses the 2 tokens
        shared.reset_local()
        before = len(self.sheet.calls)
        lead_sync.drain_due_events(min_interval=0)                         # "instance B", same minute: no tokens left
        self.assertEqual(len(self.sheet.calls), before)

    # The class enables the circuit breaker; 12 consecutive failures open it, and breaker deferrals are (correctly) not the
    # per-attempt backoff this test measures, so it runs with the breaker and the retry budget off.
    @override_settings(OPS_RETRY_JITTER=0.2, OPS_CIRCUIT_BREAKER_ENABLED=False, OPS_RETRY_BUDGET_ENABLED=False)
    def test_retry_delays_are_jittered_around_the_backoff(self):
        deltas = set()
        self.sheet.fail = True
        for i in range(12):
            ev = self.make_event(20 + i)
            lead_sync.process_event(ev)
            ev.refresh_from_db()
            d = (ev.next_attempt_at - timezone.now()).total_seconds()
            self.assertTrue(44 <= d <= 76, d)                              # 1 minute +/- 20 % (with a little scheduling slack)
            deltas.add(round(d))
        self.assertGreater(len(deltas), 1)

    @override_settings(OPS_CIRCUIT_BREAKER_ENABLED=False, OPS_RETRY_BUDGET_ENABLED=False)
    def test_with_the_protections_off_behaviour_is_the_original(self):
        self.sheet.fail = True
        ev = self.make_event(30)
        lead_sync.process_event(ev)
        ev.refresh_from_db()
        self.assertEqual((ev.status, ev.attempts), (LeadSyncEvent.PENDING, 1))

    def test_adding_a_lead_still_works_while_n8n_is_paused(self):
        self.open_breaker()
        lead = self.add_lead()                                             # the CRM workflow is untouched
        self.assertTrue(Lead.objects.filter(pk=lead.pk).exists())
        self.assertEqual(self.sheet.calls, [])
        ev = LeadSyncEvent.objects.get(lead=lead)
        self.assertEqual((ev.status, ev.attempts), (LeadSyncEvent.PENDING, 0))   # durably queued for later

    def test_the_failure_is_visible_to_the_analyzer(self):
        self.open_breaker(1200)
        s = snap(integrations=resilience.status())
        s["integrations"]["n8n"]["open_for_s"] = 1000.0
        f = analyzer.analyze(s)
        self.assertIn("integration_circuit_open", [x.code for x in f])
        self.assertEqual([x for x in f if x.code == "integration_circuit_open"][0].severity, "critical")


# ------------------------------------------------------------------ deferred export queue
@override_settings(ATTENDANCE_ENFORCED=False, CRM_JOBS_INLINE=True, OPS_RECOVERY_STEPS=0)
class DeferredExportTests(TestCase):
    def setUp(self):
        fresh()
        set_setting("staff_can_export", "1")
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True)
        PlatformOwner.objects.get_or_create(user=self.admin)
        self.staff = User.objects.create_user("rahul", password="pw", first_name="Rahul")
        self.other = User.objects.create_user("amit", password="pw", first_name="Amit")
        Lead.objects.create(customer_name="Mine Lead", contact_number="9000000001", assigned_to=self.staff)
        Lead.objects.create(customer_name="Hidden Lead", contact_number="9000000002", assigned_to=self.other)
        self.c = Client()
        self.c.force_login(self.staff)

    def pressure(self):
        actions.apply(SHED, reason="test")
        workload.reset()

    def queue_one(self, client=None, **params):
        self.pressure()
        r = (client or self.c).get(reverse("leads_export"), {"format": "csv", **params})
        self.assertEqual(r.status_code, 302, getattr(r, "content", b"")[:200])
        return BackgroundJob.objects.filter(kind="export").latest("id"), r

    def test_without_pressure_exports_are_unchanged(self):
        r = self.c.get(reverse("leads_export"), {"format": "csv"})
        self.assertEqual(r.status_code, 200)
        body = b"".join(r.streaming_content)
        self.assertIn(b"Mine Lead", body)
        self.assertNotIn(b"Hidden Lead", body)
        self.assertFalse(BackgroundJob.objects.filter(kind="export").exists())

    def test_under_pressure_the_export_is_queued_durably_not_refused(self):
        job, r = self.queue_one()
        self.assertEqual(r["Location"], reverse("job_detail", args=[job.pk]))
        self.assertEqual((job.status, job.created_by_id, job.params["model"]), ("queued", self.staff.pk, "lead"))
        self.assertTrue(AuditLog.objects.filter(action="export_queued").exists())
        self.assertFalse(AuditLog.objects.filter(action="export").exists())            # nothing was exported yet

    def test_fair_share_still_admits_one_in_four_directly(self):
        self.pressure()
        codes = [self.c.get(reverse("leads_export"), {"format": "csv"}).status_code for _ in range(4)]
        self.assertEqual(codes, [302, 302, 503, 200])        # the 3rd is refused only because this user already has 2 queued

    def test_the_prepared_file_matches_a_direct_export_and_respects_visibility(self):
        direct = b"".join(self.c.get(reverse("leads_export"), {"format": "csv"}).streaming_content)
        job, _ = self.queue_one()
        jobs.execute_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, "done")
        data, filename, ctype = deferred.read_file(job)
        self.assertIn(b"Mine Lead", data)
        self.assertNotIn(b"Hidden Lead", data)
        self.assertEqual(len(data.splitlines()), len(direct.splitlines()))
        self.assertTrue(filename.endswith(".csv"))
        self.assertIn("csv", ctype)
        self.assertTrue(AuditLog.objects.filter(action="export", details__deferred=True).exists())

    def test_filters_in_the_original_request_are_applied_when_the_file_is_built(self):
        job, _ = self.queue_one(q="Mine")
        jobs.execute_job(job.pk)
        job.refresh_from_db()
        data, _, _ = deferred.read_file(job)
        self.assertIn(b"Mine Lead", data)

    def test_permission_is_rechecked_when_the_job_runs(self):
        job, _ = self.queue_one()
        set_setting("staff_can_export", "0")
        jobs.execute_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertIn("not enabled", job.error)
        self.assertIsNone(deferred.read_file(job))

    def test_a_deactivated_account_gets_no_file(self):
        job, _ = self.queue_one()
        from .models import StaffProfile

        StaffProfile.objects.filter(user=self.staff).update(status="inactive")
        jobs.execute_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")

    def test_download_rules(self):
        job, _ = self.queue_one()
        url = reverse("deferred_export_download", args=[job.pk])
        self.assertEqual(self.c.get(url).status_code, 410)                            # not ready yet
        jobs.execute_job(job.pk)
        r = self.c.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r["Content-Disposition"])
        self.assertEqual(r["Cache-Control"], "no-store")
        self.assertIn(b"Mine Lead", r.content)
        self.assertTrue(AuditLog.objects.filter(action="export_downloaded").exists())
        stranger = Client()
        stranger.force_login(self.other)
        self.assertEqual(stranger.get(url).status_code, 404)
        admin = Client()
        admin.force_login(self.admin)
        self.assertEqual(admin.get(url).status_code, 200)
        set_setting("staff_can_export", "0")
        self.assertEqual(self.c.get(url).status_code, 403)

    def test_expired_files_are_gone_and_purged(self):
        job, _ = self.queue_one()
        jobs.execute_job(job.pk)
        job.refresh_from_db()
        result = dict(job.result)
        result["expires_at"] = (timezone.now() - datetime.timedelta(hours=1)).isoformat()
        BackgroundJob.objects.filter(pk=job.pk).update(result=result)
        self.assertEqual(self.c.get(reverse("deferred_export_download", args=[job.pk])).status_code, 410)
        self.assertEqual(deferred.purge_expired(), 1)
        job.refresh_from_db()
        self.assertNotIn("gz_b64", job.result)

    def test_queue_is_bounded_per_user_and_overall_with_an_explicit_answer(self):
        self.pressure()
        self.assertEqual(self.c.get(reverse("leads_export"), {"format": "csv"}).status_code, 302)
        self.assertEqual(self.c.get(reverse("leads_export"), {"format": "csv"}).status_code, 302)
        r = self.c.get(reverse("leads_export"), {"format": "csv"})                  # 3rd while 2 are waiting
        self.assertEqual((r.status_code, r["Retry-After"]), (503, "60"))
        self.assertIn(b"already have exports waiting", r.content)
        self.assertEqual(BackgroundJob.objects.filter(kind="export").count(), 2)    # nothing extra was created

    @override_settings(OPS_DEFERRED_MAX_QUEUE=1)
    def test_global_queue_limit(self):
        self.queue_one()
        other = Client()
        other.force_login(self.admin)
        workload.reset()
        r = other.get(reverse("contacts_export"), {"format": "csv"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(BackgroundJob.objects.filter(kind="export").count(), 1)

    @override_settings(OPS_DEFERRED_MAX_BYTES=10)
    def test_oversized_files_fail_with_a_helpful_message_and_store_nothing(self):
        job, _ = self.queue_one()
        jobs.execute_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")
        self.assertIn("Narrow the filters", job.error)
        self.assertNotIn("gz_b64", job.result)

    def test_xlsx_exports_can_be_deferred_too(self):
        self.pressure()
        self.c.get(reverse("leads_export"), {"format": "xlsx"})
        job = BackgroundJob.objects.get(kind="export")
        jobs.execute_job(job.pk)
        job.refresh_from_db()
        data, filename, _ = deferred.read_file(job)
        self.assertEqual(data[:2], b"PK")
        self.assertTrue(filename.endswith(".xlsx"))

    def test_job_page_and_polling_never_ship_the_file_bytes(self):
        job, _ = self.queue_one()
        jobs.execute_job(job.pk)
        r = self.c.get(reverse("job_detail", args=[job.pk]) + "?json=1")
        self.assertNotIn("gz_b64", r.json()["result"])
        self.assertEqual(r.json()["status"], "done")
        page = self.c.get(reverse("job_detail", args=[job.pk]))
        self.assertContains(page, reverse("deferred_export_download", args=[job.pk]))
        self.assertLess(len(r.content), 2000)

    def test_queued_exports_wait_while_pressure_lasts_then_run_on_their_own(self):
        job, _ = self.queue_one()
        self.assertFalse(deferred.start_if_allowed(job))                       # still under pressure
        self.assertEqual(deferred.drain(), 0)
        actions.rollback(SHED)                                                  # OPS_RECOVERY_STEPS=0: back to normal at once
        job.refresh_from_db()
        self.assertEqual(deferred.drain(), 1)                                   # CRM_JOBS_INLINE: runs synchronously
        job.refresh_from_db()
        self.assertEqual(job.status, "done")

    @override_settings(CRM_JOBS_MODE="worker")
    def test_worker_mode_leaves_exports_to_the_worker_and_respects_pressure(self):
        job, _ = self.queue_one()
        self.assertFalse(deferred.start_if_allowed(job))
        self.assertIsNone(jobs.claim_next_queued())                             # pressure: the worker skips it
        actions.rollback(SHED)
        self.assertEqual(jobs.claim_next_queued(), job.pk)

    def test_interrupted_exports_are_retried_a_bounded_number_of_times(self):
        job, _ = self.queue_one()
        old = timezone.now() - datetime.timedelta(hours=1)
        for expected_attempts in (1, 2):
            BackgroundJob.objects.filter(pk=job.pk).update(status="running", heartbeat=old)
            self.assertEqual(deferred.recover_stuck(), (1, 0))
            job.refresh_from_db()
            self.assertEqual((job.status, job.params["_attempts"]), ("queued", expected_attempts))
        BackgroundJob.objects.filter(pk=job.pk).update(status="running", heartbeat=old)
        self.assertEqual(deferred.recover_stuck(), (0, 1))
        job.refresh_from_db()
        self.assertEqual(job.status, "failed")

    def test_other_job_kinds_are_never_retried_automatically(self):
        other = BackgroundJob.objects.create(kind="transfer", title="t", status="running", heartbeat=timezone.now() - datetime.timedelta(hours=2))
        self.assertEqual(deferred.recover_stuck(), (0, 0))
        other.refresh_from_db()
        self.assertEqual(other.status, "running")

    def test_a_healthy_running_export_is_left_alone(self):
        job, _ = self.queue_one()
        BackgroundJob.objects.filter(pk=job.pk).update(status="running", heartbeat=timezone.now())
        self.assertEqual(deferred.recover_stuck(), (0, 0))

    @override_settings(OPS_DEFERRED_EXPORTS=False, OPS_ADMISSION_CONTROL=True)
    def test_the_feature_can_be_switched_off(self):
        self.pressure()
        r = self.c.get(reverse("leads_export"), {"format": "csv"})
        self.assertEqual(r.status_code, 503)                                    # old behaviour: plain deferral
        self.assertFalse(BackgroundJob.objects.filter(kind="export").exists())

    def test_kill_switch_means_exports_run_directly(self):
        self.pressure()
        actions.set_kill_switch(True)
        self.assertEqual(self.c.get(reverse("leads_export"), {"format": "csv"}).status_code, 200)

    def test_existing_bulk_job_kinds_are_not_affected_by_the_new_branch(self):
        job = BackgroundJob.objects.create(kind="status", title="t", status="queued", total=0, created_by=self.admin,
                                           params={"model": "lead", "scope": {"type": "ids", "ids": []}, "status": "contacted"})
        jobs.execute_job(job.pk)
        job.refresh_from_db()
        self.assertIn(job.status, ("done", "failed"))                           # it ran through the original path


# ------------------------------------------------------------------ gradual recovery
@override_settings(ATTENDANCE_ENFORCED=False, OPS_RECOVERY_STEPS=4, OPS_RECOVERY_STEP_SECONDS=60, OPS_ADMISSION_CONTROL=True)
class GradualRecoveryTests(TestCase):
    def setUp(self):
        fresh()
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True)
        PlatformOwner.objects.get_or_create(user=self.admin)

    def ended_at(self):
        return shared.read("flag:" + SHED, include_expired=True)["ended"]

    def test_the_admitted_share_ramps_up_in_stages_then_ends(self):
        actions.apply(SHED, reason="t")
        self.assertEqual(actions.shed_state()[0], "shed")
        actions.rollback(SHED)
        t = self.ended_at()
        fractions = []
        for k in range(4):
            kind, f = actions.shed_state(t + 5 + 60 * k)
            self.assertEqual(kind, "recover")
            fractions.append(f)
        self.assertEqual([round(x, 2) for x in fractions], [0.4, 0.55, 0.7, 0.85])
        self.assertEqual(fractions, sorted(fractions))
        self.assertIsNone(actions.shed_state(t + 241))                         # ramp complete: normal operation

    def test_natural_expiry_ramps_too(self):
        now = time.time()
        shared.write("flag:" + SHED, {"origin": "auto", "started": now - 400, "until": now - 10, "ended": None})
        self.assertEqual(actions.shed_state(now)[0], "recover")
        self.assertIsNone(actions.shed_state(now + 300))

    def test_admission_follows_the_fraction_deterministically(self):
        workload.reset()
        admitted = sum(workload.admit_fraction(0.4) for _ in range(100))
        self.assertEqual(admitted, 40)
        workload.reset()
        pattern = [workload.admit_fraction(0.25) for _ in range(8)]
        self.assertEqual(pattern, [False, False, False, True, False, False, False, True])

    def test_http_level_ramp_admits_more_over_time_and_never_starves(self):
        actions.apply(SHED, reason="t")
        actions.rollback(SHED)
        c = Client()
        c.force_login(self.admin)
        workload.reset()
        stage1 = [c.get(reverse("performance")).status_code for _ in range(10)]
        self.assertEqual(stage1.count(200), 4)                                  # fraction 0.4 -> 4 of 10 admitted
        self.assertIn(200, stage1[:3])
        with mock.patch("time.time", return_value=self.ended_at() + 200):       # stage 4: fraction 0.85
            workload.reset()
            stage4 = [c.get(reverse("performance")).status_code for _ in range(20)]
        self.assertGreater(stage4.count(200), stage1.count(200) * 2)
        with mock.patch("time.time", return_value=self.ended_at() + 400):
            workload.reset()
            self.assertEqual({c.get(reverse("performance")).status_code for _ in range(5)}, {200})

    def test_reapplying_during_the_ramp_goes_back_to_full_deferral_and_ramps_again_later(self):
        actions.apply(SHED, reason="t")
        actions.rollback(SHED)
        self.assertEqual(actions.shed_state()[0], "recover")
        actions.apply(SHED, reason="again")
        self.assertEqual(actions.shed_state()[0], "shed")
        actions.rollback(SHED)
        self.assertEqual(actions.shed_state()[0], "recover")

    def test_deferred_exports_are_released_at_the_ramp_rate(self):
        actions.apply(SHED, reason="t")
        actions.rollback(SHED)
        workload.reset()
        allowed = [deferred.can_run_now() for _ in range(10)]
        self.assertEqual(allowed.count(True), 4)

    def test_policy_controls_the_shed_fraction_within_bounds(self):
        policy.change({"shed_admit_every": 2}, "t", automatic=False)
        actions.apply(SHED, reason="t")
        self.assertEqual(actions.shed_state(), ("shed", 2))
        policy.change({"shed_admit_every": 99}, "t", automatic=False)
        self.assertEqual(actions.shed_state(), ("shed", 10))                   # hard upper bound


# ------------------------------------------------------------------ overload scenarios and coordination end to end
@override_settings(OPS_AUTO_MITIGATION=True, OPS_CONFIRMATIONS=2, OPS_MITIGATION_COOLDOWN_SECONDS=1800)
class OverloadScenarioTests(TestCase):
    def setUp(self):
        fresh()
        self.spike = snap(requests={"p95_ms": 5200.0, "error_rate": 0.0, "routes": [
            {"route": "performance", "count": 80, "p95_ms": 5200.0, "avg_queries": 10, "errors": 0}]})
        self.calm = snap(requests={"p95_ms": 300.0})

    def run_once(self, snapshot):
        return service.run_diagnostics(snapshot=snapshot, use_ai=False)

    def test_traffic_spike_triggers_deferral_only_after_confirmation(self):
        self.assertEqual(self.run_once(self.spike)["mitigations"], [])
        self.assertFalse(actions.shedding_active())
        self.assertIn(SHED, [m["action"] for m in self.run_once(self.spike)["mitigations"]])
        self.assertTrue(actions.shedding_active())

    def test_flapping_load_never_triggers_anything(self):
        for _ in range(6):
            self.run_once(self.spike)
            self.run_once(self.calm)
        self.assertEqual(AuditLog.objects.filter(action="ops_mitigation_applied").count(), 0)

    def test_recovery_then_relapse_cannot_cause_a_second_action_inside_the_cooldown(self):
        self.run_once(self.spike)
        self.run_once(self.spike)
        self.assertTrue(actions.shedding_active())
        self.run_once(self.calm)                                                 # recovered: rolled back early
        self.assertFalse(actions.shedding_active())
        self.run_once(self.spike)
        self.run_once(self.spike)
        self.assertEqual(AuditLog.objects.filter(action="ops_mitigation_applied", details__action=SHED).count(), 1)
        self.assertFalse(actions.shedding_active())                              # oscillation guard held

    def test_two_instances_confirm_and_apply_together(self):
        self.run_once(self.spike)                                                # instance A: confirmation 1
        shared.reset_local()
        workload.reset()                                                         # instance B (fresh process state)
        r = self.run_once(self.spike)                                            # confirmation 2 -> applied
        self.assertIn(SHED, [m["action"] for m in r["mitigations"]])
        shared.reset_local()
        self.assertTrue(actions.shedding_active())                               # instance A now sees it too

    def test_only_one_instance_runs_the_periodic_analysis(self):
        with override_settings(OPS_AUTO_ANALYZE=True, OPS_ANALYZE_INTERVAL_SECONDS=300), \
                mock.patch("crm.ops.service.threading.Thread") as thread:
            service.reset_background_state()
            self.assertTrue(service.maybe_run_in_background(now=5000.0))        # instance A
            service.reset_background_state()                                     # instance B has its own process state
            self.assertFalse(service.maybe_run_in_background(now=5000.0))       # but the shared claim is taken
            service.reset_background_state()
            self.assertTrue(service.maybe_run_in_background(now=5000.0 + 301))  # next interval: someone runs it again
        self.assertEqual(thread.call_count, 2)

    def test_everything_is_auditable_with_trigger_measurements_and_rollback_status(self):
        self.run_once(self.spike)
        self.run_once(self.spike)
        e = AuditLog.objects.filter(action="ops_mitigation_applied", details__action=SHED).get()
        for key in ("reason", "before", "scope", "rollback", "success_criterion", "automatic"):
            self.assertIn(key, e.details)
        self.assertEqual(e.details["before"]["p95_ms"], 5200.0)
        self.run_once(self.calm)
        self.assertTrue(AuditLog.objects.filter(action="ops_mitigation_rolled_back", details__action=SHED).exists())

    def test_queue_and_worker_signals(self):
        f = analyzer.analyze(snap(backlog={"jobs_oldest_age_s": 700.0, "jobs_queued": 3}))
        self.assertEqual([(x.code, x.severity) for x in f], [("queue_stalled", "warning")])
        f = analyzer.analyze(snap(backlog={"jobs_oldest_age_s": 2000.0, "jobs_queued": 3}))
        self.assertEqual(f[0].severity, "critical")
        f = analyzer.analyze(snap(backlog={"jobs_oldest_age_s": 500.0, "jobs_queued": 3}, prev_levels={"jobs_oldest_age_s": "warning"}))
        self.assertEqual(f[0].code, "queue_stalled")                             # 500 s is still above the recovery level (480)
        f = analyzer.analyze(snap(backlog={"worker_age_s": 400.0, "jobs_queued": 2}))
        self.assertEqual([(x.code, x.severity) for x in f], [("worker_down", "critical")])
        self.assertEqual(analyzer.analyze(snap(backlog={"worker_age_s": 400.0, "jobs_queued": 0})), [])
        f = analyzer.analyze(snap(backlog={"deferred_queued": 18}))
        self.assertEqual(f[0].code, "deferred_queue_full")
        f = analyzer.analyze(snap(backlog={"sync_oldest_age_s": 2400.0, "sync_pending": 9}))
        self.assertEqual((f[0].code, f[0].severity), ("sync_delayed", "critical"))

    def test_external_service_signals(self):
        s = snap(integrations={"n8n": {"state": "closed", "p95_s": 7.5}})
        self.assertEqual([x.code for x in analyzer.analyze(s)], ["integration_slow"])
        s = snap(integrations={"n8n": {"state": "open", "open_for_s": 120.0, "retry_in_s": 10.0, "open_count": 2}})
        f = analyzer.analyze(s)
        self.assertEqual((f[0].code, f[0].severity), ("integration_circuit_open", "warning"))
        self.assertEqual([x.code for x in analyzer.analyze(snap(kill_switch=True))], ["kill_switch_on"])

    def test_database_pool_pressure_and_slow_database(self):
        f = analyzer.analyze(snap(pg={"connections": 95, "max_connections": 100, "lock_waits": 0, "longest_txn_s": 5.0}))
        self.assertEqual([x.code for x in f], ["db_connections_high"])
        f = analyzer.analyze(snap(db={"ok": True, "latency_ms": 1500.0}))
        self.assertEqual((f[0].code, f[0].severity), ("db_latency_high", "critical"))
        self.assertIn(SHED, {a for a in (actions.ALLOWED) if actions.ALLOWED[a]["triggers"].get("db_latency_high")})

    def test_real_backlog_numbers_come_from_the_database(self):
        old = BackgroundJob.objects.create(kind="transfer", title="t", status="queued")
        BackgroundJob.objects.filter(pk=old.pk).update(created_at=timezone.now() - datetime.timedelta(minutes=20))
        BackgroundJob.objects.create(kind="export", title="e", status="queued")
        b = metrics.backlog()
        self.assertGreaterEqual(b["jobs_oldest_age_s"], 1190)
        self.assertEqual(b["deferred_queued"], 1)
        self.assertEqual(b["jobs_queued"], 2)

    @override_settings(CRM_JOBS_MODE="worker")
    def test_worker_heartbeat_age(self):
        BackgroundJob.objects.create(kind="transfer", title="t", status="queued")
        self.assertGreater(metrics.backlog()["worker_age_s"], 10 ** 6)           # never reported
        shared.write("worker:run_jobs", {"at": time.time() - 30})
        self.assertTrue(25 <= metrics.backlog()["worker_age_s"] <= 60)

    def test_postgres_only_statistics_are_empty_elsewhere(self):
        from django.db import connection
        stats = metrics.pg_stats()
        if connection.vendor != "postgresql":
            self.assertEqual(stats, {})                                          # SQLite: no pg_* views, no error
        else:                                                                    # on PostgreSQL the same function must really report
            self.assertNotIn("error", stats)
            self.assertEqual(set(stats), {"connections", "max_connections", "lock_waits", "longest_txn_s"})
            self.assertGreaterEqual(stats["connections"], 1)
            self.assertGreaterEqual(stats["max_connections"], stats["connections"])
