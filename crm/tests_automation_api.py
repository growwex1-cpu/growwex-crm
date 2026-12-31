"""
Run:  python manage.py test crm.tests_automation_api --settings=kota_money.settings_test

Endpoints behind the scheduled n8n automations: follow-up reminders, sync health, idempotent ack.
"""
import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import AutomationLog, Lead, LeadSyncEvent, StaffProfile

User = get_user_model()
H = {"HTTP_X_N8N_API_KEY": "secret"}


def staff(username, email="", status=StaffProfile.STATUS_ACTIVE, **kw):
    u = User.objects.create_user(username, email=email, password="pw", **kw)
    p, _ = StaffProfile.objects.get_or_create(user=u)
    p.status = status
    p.save()
    return u


def lead(owner, name, due, status=Lead.STATUS_NEW, **kw):
    return Lead.objects.create(
        form_date=timezone.localdate(), customer_name=name, contact_number="9" + str(abs(hash(name)))[:9].ljust(9, "0"),
        work_profile="Salaried", income="1", requirement="Home Loan", loan_amount=1, bank_calling="X", status=status,
        assigned_to=owner, next_followup_date=due, **{"followup_status": Lead.FOLLOWUP_PENDING, **kw})   # a due date only counts while the follow-up is pending


@override_settings(N8N_API_KEY="secret", ATTENDANCE_ENFORCED=False)
class Auth(TestCase):
    def test_every_endpoint_needs_the_key(self):
        c = Client()
        for name in ("api_automation_followups_due", "api_automation_sync_health"):
            self.assertEqual(c.get(reverse(name)).status_code, 401)
            self.assertEqual(c.get(reverse(name), HTTP_X_N8N_API_KEY="wrong").status_code, 401)
        self.assertEqual(c.post(reverse("api_automation_ack"), "{}", content_type="application/json").status_code, 401)

    @override_settings(N8N_API_KEY="")
    def test_unset_key_fails_closed(self):
        self.assertEqual(Client().get(reverse("api_automation_followups_due"), HTTP_X_N8N_API_KEY="").status_code, 401)

    def test_methods_are_enforced(self):
        self.assertEqual(Client().post(reverse("api_automation_followups_due"), **H).status_code, 405)
        self.assertEqual(Client().get(reverse("api_automation_ack"), **H).status_code, 405)


@override_settings(N8N_API_KEY="secret", ATTENDANCE_ENFORCED=False)
class FollowupsDue(TestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.asha = staff("asha", "asha@kota.test", first_name="Asha")
        self.noemail = staff("noemail", "")
        self.gone = staff("gone", "gone@kota.test", status=StaffProfile.STATUS_INACTIVE)

    def get(self):
        r = Client().get(reverse("api_automation_followups_due"), **H)
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_groups_due_and_overdue_per_staff_and_excludes_future_terminal_unassigned(self):
        lead(self.asha, "Due today", self.today)
        lead(self.asha, "Overdue", self.today - timedelta(days=3))
        lead(self.asha, "Future", self.today + timedelta(days=2))
        lead(self.asha, "Rejected", self.today, status=Lead.STATUS_REJECTED)
        lead(self.asha, "Not interested", self.today, interest=Lead.INTEREST_NOT_INTERESTED)
        lead(self.noemail, "No mail owner", self.today)
        lead(self.gone, "Inactive owner", self.today)
        data = self.get()
        self.assertEqual(data["count"], 1)
        entry = data["staff"][0]
        self.assertEqual(entry["email"], "asha@kota.test")
        self.assertEqual(entry["total"], 2)
        self.assertEqual({i["name"] for i in entry["items"]}, {"Due today", "Overdue"})
        self.assertTrue(any(i["overdue"] for i in entry["items"]))
        self.assertEqual(entry["ack_key"], f"followup-reminder:{self.today.isoformat()}:{self.asha.pk}")

    def test_no_phone_numbers_leave_the_crm(self):
        lead(self.asha, "Due today", self.today)
        body = json.dumps(self.get())
        self.assertNotIn("contact", body.lower())
        self.assertNotRegex(body, r"\b9\d{9}\b")

    def test_item_list_is_capped_but_total_is_honest(self):
        for i in range(30):
            lead(self.asha, f"L{i}", self.today)
        entry = self.get()["staff"][0]
        self.assertEqual((entry["total"], entry["shown"], len(entry["items"])), (30, 25, 25))

    def test_ack_removes_the_staff_member_for_the_rest_of_the_day_and_is_idempotent(self):
        lead(self.asha, "Due today", self.today)
        key = self.get()["staff"][0]["ack_key"]
        c = Client()
        post = lambda: c.post(reverse("api_automation_ack"), json.dumps({"ack_key": key, "kind": "followup_reminder"}), content_type="application/json", **H).json()  # noqa: E731
        self.assertEqual(post(), {"ok": True, "already": False})
        self.assertEqual(post(), {"ok": True, "already": True})
        self.assertEqual(self.get()["count"], 0)
        self.assertEqual(AutomationLog.objects.filter(key=key).count(), 1)

    def test_nothing_due_returns_empty_list(self):
        self.assertEqual(self.get(), {"ok": True, "date": self.today.isoformat(), "count": 0, "staff": []})


@override_settings(N8N_API_KEY="secret", ATTENDANCE_ENFORCED=False)
class SyncHealth(TestCase):
    def setUp(self):
        self.owner = staff("o")
        self.lead = lead(self.owner, "Z", None)

    def get(self):
        return Client().get(reverse("api_automation_sync_health"), **H).json()

    def event(self, **kw):
        return LeadSyncEvent.objects.create(lead=self.lead, lead_reference_id=self.lead.display_id, idempotency_key=f"lead-{self.lead.display_id}", **kw)

    def test_healthy_system_raises_no_alert(self):
        LeadSyncEvent.objects.all().delete()
        data = self.get()
        self.assertFalse(data["needs_alert"])
        self.assertEqual((data["failed"], data["stuck_pending"]), (0, 0))

    def test_failed_event_raises_alert_with_truncated_error_and_no_pii(self):
        LeadSyncEvent.objects.all().delete()
        self.event(status=LeadSyncEvent.FAILED, attempts=5, last_error="x" * 500)
        data = self.get()
        self.assertTrue(data["needs_alert"])
        self.assertEqual(data["failed"], 1)
        self.assertLessEqual(len(data["sample"][0]["last_error"]), 160)
        self.assertNotIn("customer_name", json.dumps(data))

    def test_old_pending_event_counts_as_stuck_recent_one_does_not(self):
        LeadSyncEvent.objects.all().delete()
        self.event(status=LeadSyncEvent.PENDING, next_attempt_at=timezone.now() - timedelta(minutes=5))
        self.assertFalse(self.get()["needs_alert"])
        LeadSyncEvent.objects.all().update(next_attempt_at=timezone.now() - timedelta(minutes=45))
        self.assertTrue(self.get()["needs_alert"])

    def test_alert_is_sent_once_per_state(self):
        LeadSyncEvent.objects.all().delete()
        self.event(status=LeadSyncEvent.FAILED, attempts=5, last_error="boom")
        first = self.get()
        self.assertTrue(first["needs_alert"])
        Client().post(reverse("api_automation_ack"), json.dumps({"ack_key": first["ack_key"], "kind": "sync_health"}), content_type="application/json", **H)
        again = self.get()
        self.assertFalse(again["needs_alert"])                     # same failure set: no repeat mail
        self.event(status=LeadSyncEvent.FAILED, attempts=5, last_error="new failure")
        self.assertTrue(self.get()["needs_alert"])                 # a NEW failure alerts again


@override_settings(N8N_API_KEY="secret")
class AckValidation(TestCase):
    def post(self, body):
        return Client().post(reverse("api_automation_ack"), body if isinstance(body, str) else json.dumps(body), content_type="application/json", **H)

    def test_rejects_bad_bodies_and_foreign_key_families(self):
        self.assertEqual(self.post("not json").status_code, 400)
        self.assertEqual(self.post({}).status_code, 400)
        self.assertEqual(self.post({"ack_key": "x" * 201, "kind": "k"}).status_code, 400)
        self.assertEqual(self.post({"ack_key": "password-reset:1", "kind": "k"}).status_code, 400)
        self.assertEqual(AutomationLog.objects.count(), 0)
