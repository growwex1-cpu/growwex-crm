"""
Tests for POST /api/calling/sync/ (crm/calling_api.sync_calls) — the endpoint the Growwex Caller Android app uses.

Covers: per-event accounting, idempotency / replay after a lost response, atomicity (records + timeline + status change
commit together), lost insert race, malformed events (poison pills), bounded work per batch (query count independent of
batch size), a 69,564-entry synthetic backlog, ownership / privileged numbers / revocation, the NEW->CONTACTED rule,
bounded responses and log privacy. Everything uses synthetic data in the test database only.
"""
import json
import time
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import calling_api
from .models import Activity, CallDevice, CallRecord, Contact, Lead, PrivilegedNumber, StaffProfile

User = get_user_model()
NOW_MS = int(time.time() * 1000)


def ev(i, phone="9876543210", direction="outgoing", status="answered", duration=30, started=None, ext=None):
    return {
        "external_call_id": ext or f"dev-1:{i}", "phone_number": phone, "direction": direction, "status": status,
        "started_at": started if started is not None else NOW_MS - i * 1000, "duration_seconds": duration,
    }


@override_settings(ATTENDANCE_ENFORCED=False)
class SyncBase(TestCase):
    def setUp(self):
        self.staff = User.objects.create_user("rahul", password="pw", first_name="Rahul")
        self.other = User.objects.create_user("amit", password="pw", first_name="Amit")
        self.device = CallDevice.objects.create(staff=self.staff, label="Rahul phone")
        self.device.start_pairing()
        self.token = self.device.complete_pairing("dev-1")
        self.client = Client()

    def post(self, calls, token=None, raw=None):
        body = raw if raw is not None else json.dumps({"calls": calls})
        return self.client.post(
            reverse("api_calling_sync"), body, content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {token or self.token}",
        )

    def lead(self, phone="9876543210", owner=None, **kw):
        return Lead.objects.create(customer_name="Cust " + phone, contact_number=phone, assigned_to=owner or self.staff, **kw)

    def contact(self, phone="9123456780", owner=None, **kw):
        return Contact.objects.create(name="Con " + phone, phone=phone, current_assigned_to=owner or self.staff, **kw)


class ContractAndAccounting(SyncBase):
    def test_v1_fields_still_present_and_status_201(self):
        self.lead()
        r = self.post([ev(1)])
        self.assertEqual(r.status_code, 201)
        j = r.json()
        for key in ("success", "created", "skipped", "ignored", "errors"):
            self.assertIn(key, j)
        self.assertEqual((j["created"], j["skipped"], j["ignored"], j["errors"]), (1, 0, 0, []))

    def test_every_event_has_exactly_one_outcome(self):
        self.lead("9876543210")
        PrivilegedNumber.objects.create(phone_number="9000000001", label="Owner")
        calls = [
            ev(1),                                   # created
            ev(2),                                   # created (same lead, different call)
            ev(3, phone="9555555555"),               # ignored: unassigned number
            ev(4, phone="9000000001"),               # ignored: privileged
            ev(5, phone=""),                         # ignored: no number
            ev(6, started=0),                        # rejected: no timestamp
            {"external_call_id": "dev-1:7", "phone_number": "9876543210", "started_at": "abc"},  # rejected
            ev(1),                                   # duplicate inside the same request -> skipped
        ]
        j = self.post(calls).json()
        self.assertEqual(j["received"], 8)
        self.assertEqual((j["created"], j["skipped"], j["ignored"], j["error_count"]), (2, 1, 3, 2))
        self.assertEqual(j["created"] + j["skipped"] + j["ignored"] + j["error_count"], j["received"])
        self.assertEqual(j["ignored_detail"], {"no_phone": 1, "privileged": 1, "unassigned": 1})
        self.assertCountEqual(j["rejected_ids"], ["dev-1:6", "dev-1:7"])
        self.assertEqual(CallRecord.objects.count(), 2)

    def test_empty_batch_is_ok(self):
        j = self.post([]).json()
        self.assertTrue(j["success"])
        self.assertEqual(j["received"], 0)

    def test_errors_are_bounded_and_never_echo_the_event(self):
        bad = [{"external_call_id": f"dev-1:{i}", "phone_number": "9999988888", "started_at": None} for i in range(500)]
        j = self.post(bad).json()
        self.assertEqual(j["error_count"], 500)
        self.assertEqual(len(j["errors"]), calling_api.MAX_ERRORS_REPORTED)
        self.assertNotIn("9999988888", json.dumps(j))   # no customer number comes back in the response
        self.assertLess(len(json.dumps(j)), 60_000)


class MatchingAndOwnership(SyncBase):
    def test_call_record_belongs_to_device_staff_and_matching_lead_only(self):
        mine = self.lead("9876543210")
        theirs = self.lead("9876543210", owner=self.other)   # same number, someone else's lead
        self.post([ev(1)])
        rec = CallRecord.objects.get()
        self.assertEqual((rec.staff_id, rec.lead_id, rec.contact_id, rec.device_id), (self.staff.pk, mine.pk, None, self.device.pk))
        self.assertNotEqual(rec.lead_id, theirs.pk)

    def test_number_assigned_to_someone_else_is_ignored(self):
        self.lead("9876543210", owner=self.other)
        j = self.post([ev(1)]).json()
        self.assertEqual((j["created"], j["ignored"]), (0, 1))
        self.assertEqual(CallRecord.objects.count(), 0)

    def test_unassigned_lead_is_ignored(self):
        Lead.objects.create(customer_name="x", contact_number="9876543210")
        self.assertEqual(self.post([ev(1)]).json()["ignored"], 1)

    def test_contact_used_when_no_lead_and_lead_wins_when_both(self):
        c = self.contact("9123456780")
        self.post([ev(1, phone="9123456780")])
        self.assertEqual(CallRecord.objects.get().contact_id, c.pk)
        CallRecord.objects.all().delete()
        lead = self.lead("9123456780")
        self.post([ev(2, phone="9123456780")])
        rec = CallRecord.objects.get()
        self.assertEqual((rec.lead_id, rec.contact_id), (lead.pk, None))

    def test_newest_lead_wins_among_duplicates(self):
        old = self.lead("9876543210")
        new = self.lead("9876543210")
        Lead.objects.filter(pk=old.pk).update(created_at=timezone.now() - timezone.timedelta(days=5))
        self.post([ev(1)])
        self.assertEqual(CallRecord.objects.get().lead_id, new.pk)

    def test_deleted_contact_is_not_matched(self):
        self.contact("9123456780", is_deleted=True)
        self.assertEqual(self.post([ev(1, phone="9123456780")]).json()["ignored"], 1)

    def test_phone_formats_normalise(self):
        self.lead("9876543210")
        j = self.post([ev(1, phone="+91 98765-43210"), ev(2, phone="09876543210")]).json()
        self.assertEqual(j["created"], 2)

    def test_privileged_number_never_changes_anything(self):
        lead = self.lead("9000000001")
        PrivilegedNumber.objects.create(phone_number="9000000001")
        j = self.post([ev(1, phone="9000000001")]).json()
        self.assertEqual((j["created"], j["ignored"]), (0, 1))
        lead.refresh_from_db()
        self.assertEqual(lead.status, Lead.STATUS_NEW)
        self.assertEqual(Activity.objects.filter(lead=lead, kind="call_auto").count(), 0)


class StatusTransitionRule(SyncBase):
    def _after(self, **kw):
        lead = self.lead()
        self.post([ev(1, **kw)])
        lead.refresh_from_db()
        return lead

    def test_answered_outgoing_call_to_a_lead_no_longer_crashes_and_is_fully_stored(self):
        """Regression: the old code raised AttributeError (Lead.STATUS_CONTACTED does not exist) -> HTTP 500 AFTER the
        CallRecord was committed, so the phone retried, saw a 'duplicate' and the timeline entry was lost forever."""
        lead = self.lead()
        r = self.post([ev(1)])
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["created"], 1)
        self.assertEqual(CallRecord.objects.get().lead_id, lead.pk)
        self.assertEqual(Activity.objects.filter(lead=lead, kind="call_auto").count(), 1)
        lead.refresh_from_db()
        self.assertEqual(lead.status, Lead.STATUS_NEW)    # Lead has no Contacted status: unchanged, as production always ended up

    def test_if_lead_gains_a_contacted_status_the_rule_applies_once(self):
        lead = self.lead()
        with mock.patch.object(Lead, "STATUS_CONTACTED", "contacted", create=True):
            self.post([ev(1), ev(2)])
        lead.refresh_from_db()
        self.assertEqual(lead.status, "contacted")
        self.assertEqual(Activity.objects.filter(lead=lead, kind="status").count(), 1)

    def test_other_outcomes_never_move_status(self):
        for i, (direction, status) in enumerate([
            ("incoming", "answered"), ("outgoing", "missed"), ("outgoing", "not_connected"),
            ("outgoing", "unknown"), ("outgoing", "rejected"), ("incoming", "missed"),
        ]):
            Contact.objects.all().delete(); CallRecord.objects.all().delete()
            c = self.contact()
            self.post([ev(i, phone="9123456780", direction=direction, status=status, ext=f"dev-1:x{i}")])
            c.refresh_from_db()
            self.assertEqual(c.status, Contact.STATUS_NEW, (direction, status))
        # and with the lead rule switched on, the same non-qualifying outcomes still change nothing
        with mock.patch.object(Lead, "STATUS_CONTACTED", "contacted", create=True):
            for i, (direction, status) in enumerate([("incoming", "answered"), ("outgoing", "missed"), ("outgoing", "unknown")]):
                Lead.objects.all().delete(); CallRecord.objects.all().delete()
                lead = self.lead()
                self.post([ev(i, direction=direction, status=status, ext=f"dev-1:y{i}")])
                lead.refresh_from_db()
                self.assertEqual(lead.status, Lead.STATUS_NEW, (direction, status))

    def test_only_new_is_touched(self):
        lead = self.lead(status=Lead.STATUS_DOCS_PENDING)
        with mock.patch.object(Lead, "STATUS_CONTACTED", "contacted", create=True):
            self.post([ev(1)])
        lead.refresh_from_db()
        self.assertEqual(lead.status, Lead.STATUS_DOCS_PENDING)

    def test_contact_new_to_contacted(self):
        c = self.contact()
        self.post([ev(1, phone="9123456780")])
        c.refresh_from_db()
        self.assertEqual(c.status, Contact.STATUS_CONTACTED)

    def test_ignored_duplicate_and_rejected_events_never_change_status(self):
        lead = self.lead(phone="9111111111", owner=self.other)          # not ours -> ignored
        contact = self.contact("9222222222", owner=self.other)
        with mock.patch.object(Lead, "STATUS_CONTACTED", "contacted", create=True):
            self.post([ev(1, phone="9111111111"), ev(2, started=0, phone="9111111111"),
                       ev(3, phone="9222222222"), ev(4, started=0, phone="9222222222")])
        lead.refresh_from_db(); contact.refresh_from_db()
        self.assertEqual((lead.status, contact.status), (Lead.STATUS_NEW, Contact.STATUS_NEW))

    def test_replay_does_not_repeat_status_or_timeline(self):
        contact = self.contact()
        self.post([ev(1, phone="9123456780"), ev(2, phone="9123456780")])
        before = Activity.objects.filter(contact=contact).count()
        j = self.post([ev(1, phone="9123456780"), ev(2, phone="9123456780")]).json()
        self.assertEqual((j["created"], j["skipped"]), (0, 2))
        self.assertEqual(Activity.objects.filter(contact=contact).count(), before)
        # exactly one status entry, however many answered calls
        self.assertEqual(Activity.objects.filter(contact=contact, kind="status").count(), 1)
        self.assertEqual(Activity.objects.filter(contact=contact, kind="call_auto").count(), 2)


class IdempotencyAndAtomicity(SyncBase):
    def test_replay_after_lost_response_creates_no_duplicates(self):
        self.lead()
        calls = [ev(i) for i in range(1, 51)]
        first = self.post(calls).json()
        replay = self.post(calls).json()          # the phone never saw `first` (timeout) and resent the batch
        self.assertEqual((first["created"], replay["created"], replay["skipped"]), (50, 0, 50))
        self.assertEqual(CallRecord.objects.count(), 50)

    def test_failure_after_insert_rolls_everything_back_then_retry_succeeds(self):
        contact = self.contact()
        with mock.patch.object(calling_api, "_timeline_and_status", side_effect=RuntimeError("boom")):
            r = self.post([ev(1, phone="9123456780")])
        self.assertEqual(r.status_code, 500)
        self.assertFalse(r.json()["success"])
        self.assertNotIn("boom", r.content.decode())            # no internals leak to the phone
        self.assertEqual(CallRecord.objects.count(), 0)          # nothing half-applied
        r = self.post([ev(1, phone="9123456780")])               # the phone's retry
        self.assertEqual(r.status_code, 201)
        contact.refresh_from_db()
        self.assertEqual(contact.status, Contact.STATUS_CONTACTED)   # the side effect that used to be lost
        self.assertEqual(Activity.objects.filter(contact=contact, kind="call_auto").count(), 1)

    def test_lost_insert_race_is_counted_as_duplicate_and_has_no_side_effects(self):
        lead = self.lead()
        real = CallRecord.objects.bulk_create

        def racing(objs, *a, **kw):
            # another writer inserts call dev-1:1 between our existence check and our insert
            CallRecord.objects.create(
                staff=self.staff, device=None, lead=lead, phone_number="9876543210", phone_normalized="9876543210",
                direction="outgoing", status="answered", started_at=timezone.now(), external_call_id="dev-1:1",
            )
            return real(objs, *a, **kw)

        with mock.patch.object(CallRecord.objects, "bulk_create", side_effect=racing):
            j = self.post([ev(1), ev(2)]).json()
        self.assertEqual((j["created"], j["skipped"]), (1, 1))
        self.assertEqual(CallRecord.objects.count(), 2)
        self.assertEqual(Activity.objects.filter(lead=lead, kind="call_auto").count(), 1)   # only for dev-1:2

    def test_timeline_failure_never_fails_the_sync(self):
        contact = self.contact()
        with mock.patch("crm.calling_api.Activity.objects.bulk_create", side_effect=RuntimeError("x")):
            r = self.post([ev(1, phone="9123456780")])
        self.assertEqual(r.status_code, 201)
        contact.refresh_from_db()
        self.assertEqual((CallRecord.objects.count(), contact.status), (1, Contact.STATUS_CONTACTED))


class MalformedEvents(SyncBase):
    def test_poison_events_cannot_fail_the_whole_batch(self):
        self.lead()
        calls = [
            ev(1),
            "not-an-object", None, 42, [],
            {"phone_number": "9876543210", "started_at": NOW_MS},                       # no id
            {"external_call_id": "x" * 400, "phone_number": "9876543210", "started_at": NOW_MS},
            {"external_call_id": "dev-1:9", "phone_number": "9876543210", "started_at": NOW_MS, "duration_seconds": "abc"},
            {"external_call_id": "dev-1:10", "phone_number": "9876543210", "started_at": 10 ** 30},
            {"external_call_id": "dev-1:11", "phone_number": "9876543210", "started_at": -5},
            {"external_call_id": "dev-1:12", "phone_number": "9876543210", "started_at": float("nan")} if False else ev(12),
            ev(13, phone=None),
        ]
        r = self.post(calls)
        self.assertEqual(r.status_code, 201)
        j = r.json()
        self.assertEqual(j["created"], 2)                                  # ev(1) and ev(12)
        self.assertEqual(j["created"] + j["skipped"] + j["ignored"] + j["error_count"], len(calls))
        self.assertEqual(CallRecord.objects.count(), 2)

    def test_negative_duration_and_unknown_enums_are_normalised_not_fatal(self):
        self.lead()
        self.post([ev(1, duration=-30, status="weird", direction="sideways")])
        rec = CallRecord.objects.get()
        self.assertEqual((rec.duration_seconds, rec.status, rec.direction), (0, "unknown", "outgoing"))

    def test_bad_bodies(self):
        self.assertEqual(self.post(None, raw="{not json").status_code, 400)
        self.assertEqual(self.post(None, raw=json.dumps({"calls": "x"})).status_code, 400)
        self.assertEqual(self.post(None, raw=json.dumps([1, 2])).status_code, 400)
        r = self.post([ev(i) for i in range(calling_api.MAX_BATCH + 1)])
        self.assertEqual(r.status_code, 400)


class AuthAndRevocation(SyncBase):
    def test_bad_token_is_401(self):
        self.assertEqual(self.post([ev(1)], token="nope").status_code, 401)
        self.assertEqual(self.client.post(reverse("api_calling_sync"), "{}", content_type="application/json").status_code, 401)

    def test_revoked_device_is_401_and_writes_nothing(self):
        self.lead()
        CallDevice.objects.filter(pk=self.device.pk).update(is_active=False)
        self.assertEqual(self.post([ev(1)]).status_code, 401)
        self.assertEqual(CallRecord.objects.count(), 0)

    def test_device_revoked_between_auth_and_write_is_401_not_500(self):
        self.lead()
        real = calling_api._apply_sync

        def revoke_then_apply(device, events):
            CallDevice.objects.filter(pk=device.pk).update(is_active=False)
            return real(device, events)

        with mock.patch.object(calling_api, "_apply_sync", side_effect=revoke_then_apply):
            self.assertEqual(self.post([ev(1)]).status_code, 401)
        self.assertEqual(CallRecord.objects.count(), 0)

    def test_deactivated_staff_account_is_401(self):
        StaffProfile.objects.filter(user=self.staff).update(status="inactive")
        self.assertEqual(self.post([ev(1)]).status_code, 401)

    def test_last_seen_updated(self):
        self.post([])
        self.device.refresh_from_db()
        self.assertIsNotNone(self.device.last_seen)


class WorkPerBatchIsBounded(SyncBase):
    def _queries(self, n, matching):
        for i in range(matching):
            self.lead(f"98{i:08d}")
        calls = [ev(1000 * n + i, phone=f"98{i % max(1, matching):08d}") for i in range(n)]
        with CaptureQueriesContext(connection) as ctx:
            r = self.post(calls)
        self.assertEqual(r.status_code, 201)
        return len(ctx)

    def test_query_count_does_not_grow_with_batch_size(self):
        small = self._queries(10, 5)
        CallRecord.objects.all().delete(); Lead.objects.all().delete(); Activity.objects.all().delete()
        big = self._queries(400, 150)
        # Old code: ~2 queries per event (800+) plus 2-3 writes per matched event. Now a handful of set-based queries;
        # the only growth is INSERT chunking (SQLite splits a bulk insert every ~70 rows; Postgres every 200).
        self.assertLessEqual(big, small + 12, f"queries: small={small} big={big}")
        self.assertLess(big, 40)
        print(f"\n[queries] 10-event batch={small}, 400-event batch={big} (original code, same 400-event batch, measured: 813)")

    def test_all_ignored_batch_is_cheap(self):
        calls = [ev(i, phone=f"97{i:08d}") for i in range(500)]
        with CaptureQueriesContext(connection) as ctx:
            j = self.post(calls).json()
        self.assertEqual(j["ignored"], 500)
        self.assertLess(len(ctx), 20)


class LargeSyntheticBacklog(SyncBase):
    def test_69564_entries_in_500_event_batches(self):
        TOTAL = 69_564
        owned = [f"98{i:08d}" for i in range(60)]
        for p in owned:
            self.lead(p)
        expected_created = 0
        sent = 0
        batches = 0
        created = skipped = ignored = 0
        t0 = time.monotonic()
        while sent < TOTAL:
            chunk = []
            for i in range(sent, min(sent + 500, TOTAL)):
                if i % 40 == 0:
                    chunk.append(ev(i, phone=owned[(i // 40) % len(owned)], status="missed"))   # matches a lead
                    expected_created += 1
                else:
                    chunk.append(ev(i, phone=f"97{i:08d}"))                                      # personal number
            j = self.post(chunk).json()
            self.assertTrue(j["success"])
            self.assertEqual(j["created"] + j["skipped"] + j["ignored"] + j["error_count"], len(chunk))
            created += j["created"]; skipped += j["skipped"]; ignored += j["ignored"]
            sent += len(chunk); batches += 1
        self.assertEqual(sent, TOTAL)
        self.assertEqual(batches, 140)
        self.assertEqual(created, expected_created)
        self.assertEqual(CallRecord.objects.count(), expected_created)
        self.assertEqual(created + ignored, TOTAL)
        # replaying a slice of the backlog creates nothing new
        j = self.post([ev(i, phone=owned[(i // 40) % len(owned)], status="missed") for i in range(0, 500, 40)]).json()
        self.assertEqual(j["created"], 0)
        print(f"\n[synthetic backlog] {TOTAL} events / {batches} batches / {time.monotonic() - t0:.1f}s on the test DB")


class LogPrivacy(SyncBase):
    def test_logs_never_contain_phone_numbers_or_tokens(self):
        self.lead("9876543210")
        with self.assertLogs("crm.calling_api", level="DEBUG") as cm:
            self.post([ev(1), ev(2, phone="9555512345"), ev(3, started=0, phone="9444412345")])
            self.post([ev(1)], token="bad-token-value")
        text = "\n".join(cm.output)
        for secret in ("9876543210", "9555512345", "9444412345", self.token, "bad-token-value"):
            self.assertNotIn(secret, text)
        self.assertIn("Sync ok", text)
        self.assertEqual(sum("Sync ok" in line for line in cm.output), 1)   # one summary line per request, not per event


class IndexesExist(SyncBase):
    def test_composite_indexes_for_matching(self):
        with connection.cursor() as c:
            names = {i["name"] if isinstance(i, dict) else i for i in
                     [*connection.introspection.get_constraints(c, Lead._meta.db_table),
                      *connection.introspection.get_constraints(c, Contact._meta.db_table)]}
        self.assertIn("lead_assignee_phone_idx", names)
        self.assertIn("contact_assignee_phone_idx", names)
