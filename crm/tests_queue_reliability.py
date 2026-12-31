"""
Run:  python manage.py test crm.tests_queue_reliability --settings=kota_money.settings_test

Lead-sync queue: pending events are drained and completed, failures retry automatically with exponential back-off, a
failing/slow n8n never blocks other leads, nothing is silently discarded, concurrent workers cannot send the same event
twice, the worker heartbeat is recorded, and the Operations warning names the real cause. Nothing touches the network:
requests.post is replaced by a fake.
"""
from datetime import timedelta
from io import StringIO
from unittest import mock

import requests
from tenancy.models import PlatformOwner
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import lead_sync, webhooks
from .models import Lead, LeadSyncEvent, WebhookConfig
from .ops import metrics, shared, sync_health
from .tests_lead_sync import VALID, FakeSheet

User = get_user_model()
SECRET = "s3cr3t-token-abc123def456"
HOOK = f"https://n8n.example.com/webhook/lead-{SECRET}"


def http_error(status):
    response = mock.Mock(status_code=status)
    exc = requests.exceptions.HTTPError(f"{status} Server Error for url: {HOOK}")
    exc.response = response
    response.raise_for_status = mock.Mock(side_effect=exc)
    return response


@override_settings(ATTENDANCE_ENFORCED=False, CRM_JOBS_INLINE=True, CRM_LEAD_SYNC_AUTODISPATCH=True,
                   CRM_LEAD_SYNC_MIN_INTERVAL=0, OPS_RETRY_JITTER=0.0)
class QueueBase(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True)
        PlatformOwner.objects.get_or_create(user=self.admin)
        self.staff = User.objects.create_user("rahul", password="pw", first_name="Rahul")
        self.sheet = FakeSheet()
        self.post = mock.Mock(side_effect=self.sheet.post)
        for patcher in (mock.patch("crm.settings_store.get_n8n_webhook_url", return_value=HOOK),
                        mock.patch("crm.n8n_integration.requests.post", self.post)):
            patcher.start()
            self.addCleanup(patcher.stop)
        lead_sync._stop.clear()
        lead_sync._beat["last"] = 0.0
        lead_sync._kick["last"] = 0.0
        shared.reset_local()
        self.addCleanup(lead_sync._stop.clear)

    def lead(self, n=1):
        lead = Lead.objects.create(customer_name=f"Queue Lead {n}", contact_number=f"90000001{n:02d}")
        lead_sync.enqueue_lead_sync(lead, "test")
        return lead

    def event(self, lead):
        return LeadSyncEvent.objects.filter(lead=lead).order_by("-id").first()

    def make_due(self, ev):
        LeadSyncEvent.objects.filter(pk=ev.pk).update(next_attempt_at=timezone.now() - timedelta(seconds=1))


class Processing(QueueBase):
    def test_pending_event_is_sent_and_marked_completed(self):
        lead = self.lead()
        self.assertEqual(self.event(lead).status, LeadSyncEvent.PENDING)
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 1)
        ev = self.event(lead)
        self.assertEqual((ev.status, ev.attempts), (LeadSyncEvent.SUCCESS, 1))
        self.assertIsNotNone(ev.finished_at)
        lead.refresh_from_db()
        self.assertEqual(lead.n8n_sync_status, Lead.N8N_SYNC_SUCCESS)
        self.assertEqual(len(self.sheet.rows), 1)

    def test_management_command_drains_due_events(self):
        lead = self.lead()
        out = StringIO()
        call_command("process_lead_sync", stdout=out)
        self.assertIn("Processed 1", out.getvalue())
        self.assertEqual(self.event(lead).status, LeadSyncEvent.SUCCESS)

    def test_status_command_reports_counts_and_sends_nothing(self):
        self.lead()
        out = StringIO()
        call_command("process_lead_sync", "--status", stdout=out)
        self.assertIn("Pending", out.getvalue())
        self.post.assert_not_called()


class RetryAndBackoff(QueueBase):
    def test_failure_is_retried_automatically_with_back_off(self):
        lead = self.lead()
        self.sheet.fail = True
        lead_sync.drain_due_events(min_interval=0)
        ev = self.event(lead)
        self.assertEqual((ev.status, ev.attempts), (LeadSyncEvent.PENDING, 1))                 # kept, never dropped
        self.assertGreaterEqual(ev.next_attempt_at, timezone.now() + timedelta(seconds=50))   # ~1 minute
        self.assertTrue(ev.last_error)
        calls = self.post.call_count
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 0)                        # not due yet: no hammering
        self.assertEqual(self.post.call_count, calls)

        self.make_due(ev)
        self.sheet.fail = False
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 1)                        # the next pass retries by itself
        ev = self.event(lead)
        self.assertEqual((ev.status, ev.attempts), (LeadSyncEvent.SUCCESS, 2))
        self.assertEqual(len(self.sheet.rows), 1)                                              # still exactly one Sheet row

    def test_back_off_grows_exponentially(self):
        lead = self.lead()
        self.sheet.fail = True
        waits = []
        for _ in range(3):
            lead_sync.drain_due_events(min_interval=0)
            ev = self.event(lead)
            waits.append((ev.next_attempt_at - timezone.now()).total_seconds())
            self.make_due(ev)
        self.assertLess(waits[0], waits[1])
        self.assertLess(waits[1], waits[2])
        self.assertGreater(waits[2], 600)                                                      # 3rd failure waits 15 minutes

    def test_connection_failure_does_not_block_other_leads(self):
        a, b = self.lead(1), self.lead(2)

        def selective(url, json=None, headers=None, timeout=None):
            if json["lead_reference_id"] == a.display_id:
                raise requests.exceptions.ConnectionError("n8n down for this one")
            return self.sheet.post(url, json=json, headers=headers, timeout=timeout)

        self.post.side_effect = selective
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 2)
        self.assertEqual(self.event(a).status, LeadSyncEvent.PENDING)
        self.assertEqual(self.event(b).status, LeadSyncEvent.SUCCESS)

    def test_http_500_is_retried_and_the_secret_url_is_not_stored(self):
        lead = self.lead()
        self.post.side_effect = lambda *a, **k: http_error(500)
        lead_sync.drain_due_events(min_interval=0)
        ev = self.event(lead)
        self.assertEqual((ev.status, ev.http_status), (LeadSyncEvent.PENDING, 500))
        self.assertNotIn(SECRET, ev.last_error)
        lead.refresh_from_db()
        self.assertNotIn(SECRET, lead.n8n_error)
        self.assertEqual(WebhookConfig.objects.get(key="lead_sync").last_http_status, 500)

    def test_timeout_is_retried_and_never_left_processing(self):
        lead = self.lead()
        self.post.side_effect = requests.exceptions.Timeout(f"timed out talking to {HOOK}")
        lead_sync.drain_due_events(min_interval=0)
        ev = self.event(lead)
        self.assertEqual(ev.status, LeadSyncEvent.PENDING)
        self.assertNotEqual(ev.status, LeadSyncEvent.PROCESSING)
        self.assertNotIn(SECRET, ev.last_error)

    def test_permanent_failure_is_reported_and_kept_never_deleted(self):
        lead = self.lead()
        ev = self.event(lead)
        LeadSyncEvent.objects.filter(pk=ev.pk).update(attempts=lead_sync.MAX_ATTEMPTS - 1)
        self.sheet.fail = True
        lead_sync.drain_due_events(min_interval=0)
        ev = self.event(lead)
        self.assertEqual(ev.status, LeadSyncEvent.FAILED)
        self.assertIsNotNone(ev.finished_at)
        self.assertTrue(ev.last_error)
        lead.refresh_from_db()
        self.assertEqual(lead.n8n_sync_status, Lead.N8N_SYNC_FAILED)
        self.assertEqual(metrics.backlog()["sync_failed_recent"], 1)

        LeadSyncEvent.objects.filter(pk=ev.pk).update(created_at=timezone.now() - timedelta(days=90))
        call_command("process_lead_sync", "--prune-days", "30", stdout=StringIO())
        self.assertTrue(LeadSyncEvent.objects.filter(pk=ev.pk).exists())                       # failed events are never pruned

        self.sheet.fail = False
        out = StringIO()
        call_command("process_lead_sync", "--requeue-failed", stdout=out)
        self.assertEqual(self.event(lead).status, LeadSyncEvent.SUCCESS)                        # operator can give it another round

    def test_prune_removes_only_finished_events(self):
        lead = self.lead()
        lead_sync.drain_due_events(min_interval=0)
        ev = self.event(lead)
        LeadSyncEvent.objects.filter(pk=ev.pk).update(created_at=timezone.now() - timedelta(days=90))
        call_command("process_lead_sync", "--prune-days", "30", stdout=StringIO())
        self.assertFalse(LeadSyncEvent.objects.filter(pk=ev.pk).exists())


class DuplicatesAndConcurrency(QueueBase):
    def test_repeated_edits_coalesce_into_one_pending_event(self):
        lead = self.lead()
        for _ in range(5):
            lead_sync.enqueue_lead_sync(lead, "edit")
        self.assertEqual(LeadSyncEvent.objects.filter(lead=lead, status=LeadSyncEvent.PENDING).count(), 1)

    def test_database_refuses_a_second_pending_or_processing_event(self):
        lead = self.lead()
        with self.assertRaises(IntegrityError), transaction.atomic():
            LeadSyncEvent.objects.create(lead=lead, lead_reference_id=lead.display_id, idempotency_key="x", status=LeadSyncEvent.PENDING)
        ev = self.event(lead)
        LeadSyncEvent.objects.filter(pk=ev.pk).update(status=LeadSyncEvent.PROCESSING, started_at=timezone.now())
        with self.assertRaises(IntegrityError), transaction.atomic():
            LeadSyncEvent.objects.create(lead=lead, lead_reference_id=lead.display_id, idempotency_key="y", status=LeadSyncEvent.PROCESSING)

    def test_only_one_worker_can_claim_an_event(self):
        lead = self.lead()
        ev = self.event(lead)
        self.assertTrue(lead_sync._claim(ev))
        self.assertFalse(lead_sync._claim(ev))                                                  # the second worker loses the race
        self.assertEqual(self.event(lead).attempts, 1)

    def test_an_event_another_worker_is_sending_is_not_sent_again(self):
        lead = self.lead()
        LeadSyncEvent.objects.filter(pk=self.event(lead).pk).update(status=LeadSyncEvent.PROCESSING, started_at=timezone.now())
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 0)
        self.post.assert_not_called()

    def test_event_left_processing_by_a_dead_worker_is_recovered_and_sent(self):
        lead = self.lead()
        LeadSyncEvent.objects.filter(pk=self.event(lead).pk).update(
            status=LeadSyncEvent.PROCESSING, started_at=timezone.now() - timedelta(minutes=10))
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 1)
        self.assertEqual(self.event(lead).status, LeadSyncEvent.SUCCESS)

    def test_idempotency_key_is_stable_across_retries_and_never_duplicates_the_sheet_row(self):
        lead = self.lead()
        self.sheet.fail = True
        lead_sync.drain_due_events(min_interval=0)
        self.make_due(self.event(lead))
        self.sheet.fail = False
        lead_sync.drain_due_events(min_interval=0)
        keys = {c["headers"]["Idempotency-Key"] for c in self.sheet.calls}
        self.assertEqual(keys, {f"lead-{lead.display_id}"})
        self.assertEqual(len(self.sheet.rows), 1)

    def test_a_pass_stops_at_its_time_budget_and_leaves_the_rest_queued(self):
        leads = [self.lead(n) for n in range(1, 4)]
        self.assertEqual(lead_sync.drain_due_events(min_interval=0, max_seconds=-1), 0)
        self.assertEqual(LeadSyncEvent.objects.filter(status=LeadSyncEvent.PENDING).count(), 3)
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 3)
        self.assertTrue(all(self.event(x).status == LeadSyncEvent.SUCCESS for x in leads))

    def test_graceful_stop_finishes_nothing_new(self):
        self.lead()
        lead_sync.request_stop()
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 0)
        self.post.assert_not_called()


class DisabledWorkflow(QueueBase):
    def test_disabled_workflow_leaves_events_queued_untouched(self):
        lead = self.lead()
        WebhookConfig.objects.filter(key="lead_sync").update(is_enabled=False)
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 0)
        ev = self.event(lead)
        self.assertEqual((ev.status, ev.attempts), (LeadSyncEvent.PENDING, 0))
        self.post.assert_not_called()
        WebhookConfig.objects.filter(key="lead_sync").update(is_enabled=True)
        self.assertEqual(lead_sync.drain_due_events(min_interval=0), 1)                         # re-enabled: drains by itself


class Heartbeat(QueueBase):
    def test_every_drain_pass_records_a_heartbeat(self):
        self.assertIsNone(shared.read(lead_sync.HEARTBEAT_KEY, include_expired=True))
        lead_sync.drain_due_events(min_interval=0)                                              # even an empty pass
        beat = shared.read(lead_sync.HEARTBEAT_KEY, include_expired=True)
        self.assertIsNotNone(beat)
        self.assertLess(abs(beat["at"] - timezone.now().timestamp()), 5)

    def test_heartbeat_is_throttled_but_can_be_forced(self):
        lead_sync.heartbeat("worker", force=True)
        first = shared.read(lead_sync.HEARTBEAT_KEY, include_expired=True)["at"]
        lead_sync.heartbeat("drain")                                                            # within 10 s: no second write
        self.assertEqual(shared.read(lead_sync.HEARTBEAT_KEY, include_expired=True)["at"], first)
        self.assertEqual(shared.read(lead_sync.HEARTBEAT_KEY, include_expired=True)["source"], "worker")

    def test_dashboard_metric_reads_the_heartbeat_age(self):
        lead_sync.heartbeat("worker", force=True)
        self.assertLess(metrics.backlog()["sync_worker_age_s"], 10)


class WebFallback(QueueBase):
    """kick_if_stalled: restarts a stalled queue from the web process when no worker is running (off-request thread)."""

    def run_kick(self, **overrides):
        with override_settings(CRM_JOBS_INLINE=False, CRM_LEAD_SYNC_AUTODISPATCH=True, **overrides), \
                mock.patch("crm.lead_sync._start_drain_thread") as start:
            started = lead_sync.kick_if_stalled()
        return started, start

    def test_starts_a_drain_when_events_are_due_and_nothing_has_drained(self):
        self.lead()
        started, start = self.run_kick()
        self.assertTrue(started)
        start.assert_called_once()

    def test_does_nothing_when_a_worker_is_alive(self):
        self.lead()
        lead_sync.heartbeat("worker", force=True)
        started, start = self.run_kick()
        self.assertFalse(started)
        start.assert_not_called()

    def test_does_nothing_when_nothing_is_due(self):
        lead = self.lead()
        LeadSyncEvent.objects.filter(pk=self.event(lead).pk).update(next_attempt_at=timezone.now() + timedelta(minutes=30))
        started, _ = self.run_kick()
        self.assertFalse(started)

    def test_is_throttled(self):
        self.lead()
        self.run_kick()
        started, start = self.run_kick()
        self.assertFalse(started)
        start.assert_not_called()

    def test_never_runs_in_inline_or_disabled_autodispatch_mode(self):
        self.lead()
        with override_settings(CRM_LEAD_SYNC_AUTODISPATCH=False), mock.patch("crm.lead_sync._start_drain_thread") as start:
            self.assertFalse(lead_sync.kick_if_stalled())
        with override_settings(CRM_JOBS_INLINE=True), mock.patch("crm.lead_sync._start_drain_thread") as start:
            self.assertFalse(lead_sync.kick_if_stalled())
        start.assert_not_called()


class QueueWarningAccuracy(QueueBase):
    """The Operations warning must name the real cause and never blame n8n just because an event is pending."""

    def due_event(self, seconds_ago=1578):
        lead = self.lead()
        LeadSyncEvent.objects.filter(pk=self.event(lead).pk).update(next_attempt_at=timezone.now() - timedelta(seconds=seconds_ago))
        return lead

    def kind(self):
        bl = metrics.backlog()
        return sync_health.classify(bl), bl

    def test_the_reported_incident_is_a_stopped_worker(self):
        self.due_event()                                    # pending=1, oldest_age_s~1578, nothing ever drained
        kind, bl = self.kind()
        self.assertEqual(bl["sync_pending"], 1)
        self.assertGreaterEqual(bl["sync_oldest_age_s"], 1500)
        self.assertEqual(kind, "worker_stopped")
        self.assertFalse(bl["sync_n8n_failing"])

    def test_pending_with_a_live_worker_and_no_failures_is_just_delayed(self):
        self.due_event()
        lead_sync.heartbeat("worker", force=True)
        kind, bl = self.kind()
        self.assertEqual(kind, "delayed")
        self.assertFalse(bl["sync_n8n_failing"])

    def test_recent_delivery_failures_with_a_live_worker_mean_n8n_unreachable(self):
        self.due_event()
        lead_sync.heartbeat("worker", force=True)
        webhooks.record_result("lead_sync", False, error="Could not connect to the webhook host.")
        kind, bl = self.kind()
        self.assertTrue(bl["sync_n8n_failing"])
        self.assertEqual(kind, "n8n_unreachable")

    def test_a_later_success_clears_the_n8n_failure(self):
        self.due_event()
        lead_sync.heartbeat("worker", force=True)
        webhooks.record_result("lead_sync", False, error="x")
        WebhookConfig.objects.filter(key="lead_sync").update(last_error_at=timezone.now() - timedelta(minutes=2))
        webhooks.record_result("lead_sync", True, http_status=200)
        _, bl = self.kind()
        self.assertFalse(bl["sync_n8n_failing"])

    def test_a_retry_waiting_for_its_back_off_is_not_a_warning(self):
        lead = self.lead()
        self.sheet.fail = True
        lead_sync.drain_due_events(min_interval=0)           # fails once: back-off ~1 min, not yet due
        kind, bl = self.kind()
        self.assertEqual(bl["sync_retrying"], 1)
        self.assertEqual(kind, "ok")

    def test_young_queue_is_not_a_warning(self):
        self.due_event(seconds_ago=20)
        self.assertEqual(self.kind()[0], "ok")

    def test_disabled_workflow_is_reported_as_such(self):
        self.due_event()
        WebhookConfig.objects.filter(key="lead_sync").update(is_enabled=False)
        self.assertEqual(self.kind()[0], "workflow_disabled")

    def test_dashboard_shows_the_new_panel_without_blaming_n8n(self):
        self.due_event()
        client = Client()
        client.force_login(self.admin)
        response = client.get(reverse("ops_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Lead sync worker heartbeat")
        self.assertContains(response, "n8n connectivity")
        self.assertContains(response, "Worker stopped")


class AddLeadDoesNotWaitForN8n(QueueBase):
    """Phase 7: the Add Lead request must not make an HTTP call to n8n (a slow n8n would hold a web worker)."""

    def setUp(self):
        super().setUp()
        self.client_staff = Client()
        self.client_staff.force_login(self.staff)

    @override_settings(CRM_LEAD_SYNC_INLINE_CREATE=False, CRM_LEAD_SYNC_AUTODISPATCH=False)
    def test_default_path_queues_and_makes_no_n8n_call_in_the_request(self):
        with mock.patch("crm.views.send_lead_to_n8n") as inline:
            response = self.client_staff.post(reverse("lead_create"), VALID)
        self.assertEqual(response.status_code, 302)
        inline.assert_not_called()
        self.post.assert_not_called()
        lead = Lead.objects.latest("id")
        self.assertEqual(self.event(lead).status, LeadSyncEvent.PENDING)                       # durable, delivered by the drain
        follow = self.client_staff.get(response["Location"])
        self.assertIn("automation sync is pending", " ".join(str(m) for m in follow.context["messages"]))

    @override_settings(CRM_LEAD_SYNC_INLINE_CREATE=False, CRM_LEAD_SYNC_AUTODISPATCH=False)
    def test_a_down_n8n_cannot_slow_or_fail_the_request(self):
        self.sheet.fail = True
        response = self.client_staff.post(reverse("lead_create"), VALID)
        self.assertEqual(response.status_code, 302)
        self.post.assert_not_called()
        self.assertTrue(Lead.objects.filter(customer_name=VALID["customer_name"]).exists())

    @override_settings(CRM_LEAD_SYNC_INLINE_CREATE=True)
    def test_legacy_inline_path_is_still_available_behind_the_flag(self):
        with mock.patch("crm.views.send_lead_to_n8n", return_value=(True, "")) as inline:
            self.client_staff.post(reverse("lead_create"), VALID)
        inline.assert_called_once()
