"""
Run:  python manage.py test crm.tests_followup_report

Phase 4: the READ-ONLY historical report (records with a follow-up date but a blank follow-up status).
Verifies the numbers AND that the command never writes.
"""
import datetime
import io
import json

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from crm.management.commands.followup_backfill_report import build_report
from crm.models import Contact, Lead

TODAY = timezone.localdate()
D = datetime.timedelta


class FollowupBackfillReportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        n = iter(range(1, 1000))

        def L(days, fstatus="", **kw):
            return Lead.objects.create(customer_name="L", contact_number=f"9{next(n):09d}",
                                       next_followup_date=TODAY + D(days) if days is not None else None, followup_status=fstatus, **kw)

        def C(days, fstatus="", **kw):
            return Contact.objects.create(name="C", phone=f"8{next(n):09d}",
                                          next_followup_date=TODAY + D(days) if days is not None else None, followup_status=fstatus, **kw)
        # Leads: blank status + date
        L(-5); L(-1); L(0); L(4)                                   # 4 eligible: 2 overdue, 1 today, 1 upcoming
        L(-2, interest="not_interested")                           # terminal
        L(-2, status="rejected")                                   # terminal
        L(1, status="docs_pending")                                # eligible (upcoming)
        # NOT affected:
        L(None); L(-1, "pending"); L(-1, "done"); L(-3, "pending", interest="not_interested")  # last one: pending but terminal
        # Contacts
        C(-1); C(0); C(2, status="interested")                     # 3 eligible
        C(-1, status="not_interested")                             # terminal
        C(None); C(-1, "pending"); C(-1, "done")
        C(-1, is_deleted=True)                                     # soft-deleted: ignored

    def test_lead_numbers(self):
        r = build_report(TODAY)["leads"]
        self.assertEqual(r["total_affected"], 7)
        t = r["totals"]
        self.assertEqual((t["eligible"], t["terminal"]), (5, 2))
        self.assertEqual((t["would_be_overdue"], t["would_be_today"], t["would_be_upcoming"]), (2, 1, 2))
        self.assertEqual(r["by_status"]["rejected"]["terminal"], 1)
        self.assertEqual(r["by_status"]["docs_pending"]["would_be_upcoming"], 1)
        self.assertEqual(r["by_interest"]["not_interested"], 1)
        self.assertEqual(r["pending_rows_leaving_queue_because_terminal"], 1)
        self.assertEqual(r["stored_followup_status"]["(blank)"], 8)  # 7 affected + the undated one

    def test_contact_numbers(self):
        r = build_report(TODAY)["contacts"]
        self.assertEqual(r["total_affected"], 4)
        t = r["totals"]
        self.assertEqual((t["eligible"], t["terminal"]), (3, 1))
        self.assertEqual((t["would_be_overdue"], t["would_be_today"], t["would_be_upcoming"]), (1, 1, 1))
        self.assertEqual(r["by_status"]["not_interested"]["terminal"], 1)
        self.assertEqual(r["pending_rows_leaving_queue_because_terminal"], 0)

    def test_command_is_strictly_read_only(self):
        def snapshot():
            return (list(Lead.objects.order_by("pk").values_list("pk", "followup_status", "next_followup_date", "status", "interest", "updated_at")),
                    list(Contact.objects.order_by("pk").values_list("pk", "followup_status", "next_followup_date", "status", "updated_at")))
        before = snapshot()
        out = io.StringIO()
        with CaptureQueriesContext(connection) as q:
            call_command("followup_backfill_report", stdout=out)
            call_command("followup_backfill_report", "--json", stdout=io.StringIO())
        self.assertEqual(snapshot(), before)
        writes = [x["sql"] for x in q.captured_queries if x["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "ALTER", "DROP"))]
        self.assertEqual(writes, [])
        self.assertIn("Nothing was modified.", out.getvalue())

    def test_json_output_parses(self):
        out = io.StringIO()
        call_command("followup_backfill_report", "--json", stdout=out)
        data = json.loads(out.getvalue())
        self.assertEqual(data["leads"]["total_affected"], 7)
        self.assertEqual(data["contacts"]["total_affected"], 4)
