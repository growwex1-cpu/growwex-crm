"""
Reports & Performance Analytics: KPI maths, filters, permissions, caching, query counts and the four export
formats. Exports are opened and PARSED (csv / openpyxl / python-docx / pypdf), and every number is compared with an
independent hand count of the fixture - never just "HTTP 200".

Run:  python manage.py test crm.tests_bi
"""
import csv
import datetime
import io
import zipfile

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import bi, chartimg, report_export
from .models import Activity, Attendance, AuditLog, CallRecord, Contact, Lead, StaffProfile
from .tests_followups import FAST, mk
from .tests_roles_permissions import custom_role, person

User = get_user_model()
D = datetime.timedelta
TODAY = timezone.localdate()
LOCMEM = override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "bi-tests"}})
OCT = {"from": "2026-10-01", "to": "2026-10-31"}


def at(day, month=10, year=2026, hour=11):
    return timezone.make_aware(datetime.datetime(year, month, day, hour, 0))


def lead(name, owner, created, status="new", interest="", contacted=None, source="Website", by=None, contact=None, **kw):
    l = Lead.objects.create(customer_name=name, contact_number=kw.pop("phone", "9000000000"), assigned_to=owner,
                            created_by=by or owner, status=status, interest=interest, source=source, contact=contact, **kw)
    Lead.objects.filter(pk=l.pk).update(created_at=created, last_contacted=contacted)
    return Lead.objects.get(pk=l.pk)


def contact(name, owner, created, status="new", source="Website"):
    c = Contact.objects.create(name=name, phone="8000000000", current_assigned_to=owner, status=status, source=source)
    Contact.objects.filter(pk=c.pk).update(created_at=created)
    return c


def activity(kind, message, who, when, lead_obj):
    a = Activity.objects.create(lead=lead_obj, kind=kind, message=message, actor=who, actor_name=who.first_name)
    Activity.objects.filter(pk=a.pk).update(created_at=when)
    return a


class Fixture(TestCase):
    """
    October 2026 (hand-countable):
      Rahul (A) owns 5 leads: new, new, docs_pending, approved, rejected   | interested x3, not_interested x1 | contacted x3
      Amit  (B) owns 3 leads: processing, approved, approved               | interested x1                       | contacted x1
      => 8 leads: new 2, docs_pending 1, processing 1, approved 3, rejected 1, contacted 4, interested 4, not_interested 1
      1 lead created in September (outside October) owned by A, approved.
    """

    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("boss", "boss@x.com", "pw", first_name="Boss")
        cls.a, cls.b = mk("rahul"), mk("amit")
        c1 = contact("Conv One", cls.a, at(3), "converted")
        c2 = contact("Conv Two", cls.a, at(4), "converted")
        contact("Fresh", cls.a, at(5), "new")
        contact("Interest", cls.a, at(6), "interested")
        contact("B contact", cls.b, at(7), "new")
        contact("Sept contact", cls.a, at(15, 9), "new")
        cls.l = [
            lead("A1 comma, \"quote\"", cls.a, at(2), "new", "interested", at(3), contact=c1, by=cls.admin),
            lead("=A2 HYPERLINK(1)", cls.a, at(2), "new", "interested", at(4), contact=c2, by=cls.admin),
            lead("A3 हिन्दी नाम", cls.a, at(9), "docs_pending", "not_interested", None, source="Referral"),
            lead("A4", cls.a, at(15), "approved", "", at(16), source="Referral"),
            lead("A5", cls.a, at(30), "rejected", "interested", None),
            lead("B1", cls.b, at(9), "processing", "interested", at(10)),
            lead("B2", cls.b, at(15), "approved", "", None),
            lead("B3", cls.b, at(20), "approved", "", None),
        ]
        cls.sept = lead("Sept lead", cls.a, at(15, 9), "approved")
        for d, who in ((5, cls.a), (6, cls.a), (6, cls.a), (10, cls.b)):
            activity("followup", "Follow-up marked done (was due 01/10/2026)", who, at(d), cls.l[0])
        activity("followup", "Follow-up marked done", cls.a, at(1, 9), cls.l[0])                    # September: outside
        activity("status", "Status changed: New → Documents Pending", cls.admin, at(3), cls.l[2])
        activity("status", "Status changed: New → Documents Pending", cls.admin, at(4), cls.l[2])
        activity("status", "Status changed: Processing → Approved", cls.admin, at(12), cls.l[6])
        activity("status", "Status changed: New → Rejected", cls.admin, at(1, 9), cls.l[4])          # September: outside
        for secs, st in ((30, "answered"), (60, "answered"), (0, "missed")):
            CallRecord.objects.create(staff=cls.a, phone_number="9", phone_normalized="9", direction="outgoing", status=st,
                                      started_at=at(8), duration_seconds=secs, external_call_id=f"x{secs}{st}")
        for day, h in ((2, 8), (3, 6)):
            Attendance.objects.create(user=cls.a, work_date=datetime.date(2026, 10, day), start_time=at(day, hour=10),
                                      end_time=at(day, hour=10 + h), worked_duration=D(hours=h), attendance_status="full_day")
        # pending follow-ups (relative to the real today; they are a "now" snapshot)
        Lead.objects.filter(pk=cls.l[3].pk).update(next_followup_date=TODAY - D(days=2), followup_status="pending")   # overdue (A4 approved: not terminal)
        Lead.objects.filter(pk=cls.l[5].pk).update(next_followup_date=TODAY + D(days=3), followup_status="pending")   # upcoming
        Lead.objects.filter(pk=cls.l[6].pk).update(next_followup_date=TODAY, followup_status="pending")               # due today
        Lead.objects.filter(pk=cls.l[2].pk).update(next_followup_date=TODAY - D(days=5), followup_status="pending")   # docs_pending: overdue
        Contact.objects.filter(name="Fresh").update(next_followup_date=TODAY, followup_status="pending")             # contact due today

    def setUp(self):
        cache.clear()

    def report(self, **params):
        f, errs = bi.parse_filters({**OCT, **params})
        self.assertEqual(errs, [], errs)
        return bi.build_report(f, {"calls": True, "attendance": True, "leads_detail": True, "contacts_detail": True})


@FAST
class KpiTests(Fixture):
    def test_headline_counts_match_the_fixture(self):
        k = self.report()["kpis"]
        self.assertEqual((k["total_leads"], k["new"], k["docs_pending"], k["processing"], k["approved"], k["rejected"]), (8, 2, 1, 1, 3, 1))
        self.assertEqual((k["docs_complete"], k["meeting"]), (0, 0))
        self.assertEqual((k["contacted"], k["interested"], k["not_interested"]), (4, 4, 1))

    def test_rates_use_the_right_denominators(self):
        r = self.report()["kpis"]["rates"]
        self.assertEqual(r["approval_rate"], 75.0)            # 3 approved / (3 approved + 1 rejected), not / all leads
        self.assertEqual(r["lead_to_approved"], 37.5)         # 3 / 8
        self.assertEqual(r["contact_rate"], 50.0)             # 4 / 8
        self.assertEqual(r["interest_rate"], 50.0)

    def test_contact_totals(self):
        k = self.report()["kpis"]
        self.assertEqual(k["contacts_period"], 5)             # the September contact is outside the range
        self.assertEqual(k["contacts_total"], 6)              # all-time total includes it
        c = self.report()["contacts"]
        self.assertEqual((c["total_period"], c["converted"], c["conversion_rate"]), (5, 2, 40.0))
        self.assertEqual(c["converted_leads_period"], 2)      # two October leads point at converted contacts

    def test_followup_buckets_and_completions(self):
        k = self.report()["kpis"]
        # overdue: A4 (-2d) only - A3 is "Not interested", which leaves the follow-up queue (followups.terminal_q);
        # today: B2 + the "Fresh" contact; upcoming: B1
        self.assertEqual((k["fu_overdue"], k["fu_today"], k["fu_upcoming"]), (1, 2, 1))
        self.assertEqual(k["fu_completed"], 4)                # the September completion is outside the period
        self.assertEqual(k["fu_pending"], 4)
        self.assertEqual(k["fu_total"], 8)

    def test_followup_stats_section_agrees_with_kpis(self):
        f = self.report()["followups"]
        self.assertEqual((f["today"], f["upcoming"], f["overdue"], f["completed"]), (2, 1, 1, 4))
        self.assertEqual(sum(f["completion_trend"]["values"]), 4)

    def test_cards_are_the_15_requested_and_use_real_values(self):
        cards = {c["key"]: c for c in self.report()["cards"]}
        self.assertEqual(len(cards), 15)
        self.assertEqual(cards["total_leads"]["value"], 8)
        self.assertEqual(cards["contacts_total"]["value"], 6)
        self.assertEqual(cards["fu_completed"]["value"], 4)


@FAST
class DistributionAndTrendTests(Fixture):
    def test_status_distribution_counts_and_percentages(self):
        s = self.report()["status"]
        rows = {r["key"]: r for r in s["rows"]}
        self.assertEqual(s["total"], 8)
        self.assertEqual((rows["new"]["value"], rows["approved"]["value"], rows["rejected"]["value"]), (2, 3, 1))
        self.assertEqual(rows["approved"]["percent"], 37.5)
        self.assertAlmostEqual(sum(r["percent"] for r in s["rows"]), 100.0, places=1)

    def test_daily_trend_is_exact_and_zero_filled(self):
        t = self.report(grain="day")["trend"]
        self.assertEqual(len(t["labels"]), 31)                # every day shown, empty days are 0 not missing
        self.assertEqual(t["values"][1], 2)                   # 2 Oct
        self.assertEqual(t["values"][8], 2)                   # 9 Oct (A3 + B1)
        self.assertEqual(t["values"][14], 2)                  # 15 Oct
        self.assertEqual(t["total"], 8)

    def test_weekly_and_monthly_buckets_add_up(self):
        for grain in ("week", "month"):
            t = self.report(grain=grain)["trend"]
            self.assertEqual(sum(t["values"]), 8, grain)
        self.assertEqual(self.report(grain="month")["trend"]["values"], [8])

    def test_previous_period_comparison_only_with_data(self):
        k = self.report()["kpis"]
        # previous equal period = 30 Aug .. 30 Sep: holds exactly the September lead
        self.assertEqual(k["prev"]["total_leads"], 1)
        self.assertEqual(k["delta"]["total_leads"], 700.0)
        # a period whose previous period is empty must say None, never a made-up percentage
        f, _ = bi.parse_filters({"from": "2026-08-01", "to": "2026-08-31"})
        self.assertIsNone(bi.kpis(f)["delta"]["total_leads"])

    def test_funnel_stages(self):
        stages = {s["label"]: s["value"] for s in self.report()["funnel"]["stages"]}
        self.assertEqual(stages["Leads created"], 8)
        self.assertEqual(stages["Contacted"], 4)
        self.assertEqual(stages["Interested"], 4)
        self.assertEqual(stages["Approved"], 3)

    def test_transitions_from_history(self):
        t = self.report()["transitions"]
        rows = {(r["from"], r["to"]): r["count"] for r in t["rows"]}
        self.assertEqual(rows[("New", "Documents Pending")], 2)
        self.assertEqual(rows[("Processing", "Approved")], 1)
        self.assertNotIn(("New", "Rejected"), rows)           # September transition is outside the period
        self.assertEqual(sum(t["approvals"]["approved"]), 1)

    def test_conversion_trend_is_cohort_based(self):
        c = self.report(grain="month")["conversion_trend"]
        self.assertEqual(c["counts"], [8])
        self.assertEqual(c["values"], [37.5])


@FAST
class FilterTests(Fixture):
    def test_date_range_excludes_outside_records(self):
        self.assertEqual(self.report(**{"from": "2026-10-10", "to": "2026-10-20"})["kpis"]["total_leads"], 3)   # A4, B2, B3
        self.assertEqual(self.report(**{"from": "2026-09-01", "to": "2026-09-30"})["kpis"]["total_leads"], 1)

    def test_staff_filter_follows_assigned_owner(self):
        a = self.report(staff=str(self.a.pk))["kpis"]
        self.assertEqual((a["total_leads"], a["approved"], a["rejected"]), (5, 1, 1))
        b = self.report(staff=str(self.b.pk))["kpis"]
        self.assertEqual((b["total_leads"], b["approved"], b["processing"]), (3, 2, 1))

    def test_status_and_source_filters(self):
        self.assertEqual(self.report(status="approved")["kpis"]["total_leads"], 3)
        self.assertEqual(self.report(source="Referral")["kpis"]["total_leads"], 2)
        self.assertEqual(self.report(status="approved", source="Referral")["kpis"]["total_leads"], 1)

    def test_validation_falls_back_and_reports_errors(self):
        f, errs = bi.parse_filters({"from": "garbage", "to": "2026-10-31", "staff": "999999", "status": "nope"})
        self.assertEqual(len(errs), 3)
        self.assertIsNone(f.staff)
        self.assertEqual(f.status, "")
        f, errs = bi.parse_filters({"from": "2026-11-01", "to": "2026-10-01"})
        self.assertTrue(errs)
        f, errs = bi.parse_filters({"from": "2000-01-01", "to": "2026-10-31"})
        self.assertLessEqual(f.days, bi.MAX_RANGE_DAYS)
        self.assertTrue(errs)

    def test_both_date_formats_are_accepted(self):
        f, errs = bi.parse_filters({"from": "01/10/2026", "to": "31/10/2026"})
        self.assertEqual((f.start, f.end, errs), (datetime.date(2026, 10, 1), datetime.date(2026, 10, 31), []))


@FAST
class StaffAnalyticsTests(Fixture):
    def row(self, user, **p):
        return next(r for r in self.report(**p)["staff"] if r["id"] == user.pk)

    def test_lead_columns_for_each_staff_member(self):
        a, b = self.row(self.a), self.row(self.b)
        self.assertEqual((a["leads_assigned"], a["contacted"], a["interested"], a["not_interested"]), (5, 3, 3, 1))
        self.assertEqual((a["docs_pending"], a["approved"], a["rejected"], a["processing"]), (1, 1, 1, 0))
        self.assertEqual((b["leads_assigned"], b["contacted"], b["interested"], b["approved"], b["processing"]), (3, 1, 1, 2, 1))
        self.assertEqual(a["approval_rate"], 50.0)
        self.assertEqual(b["approval_rate"], 100.0)

    def test_assigned_and_created_are_not_interchangeable(self):
        a = self.row(self.a)
        # Boss (admin) entered A1 and A2 for Rahul: they count as assigned to Rahul, created by Boss
        self.assertEqual(a["leads_assigned"], 5)
        self.assertEqual(a["leads_created"], 3)               # A3, A4, A5 were created by Rahul himself

    def test_contacts_and_followups_per_staff(self):
        a, b = self.row(self.a), self.row(self.b)
        self.assertEqual((a["contacts_assigned"], a["contacts_converted"]), (4, 2))
        self.assertEqual((a["fu_done"], b["fu_done"]), (3, 1))
        self.assertEqual((a["fu_overdue"], b["fu_overdue"]), (1, 0))

    def test_calls_and_attendance_only_when_authorised(self):
        a = self.row(self.a)
        self.assertEqual((a["calls_total"], a["calls_answered"], a["talk_seconds"]), (3, 2, 90))
        self.assertEqual((a["att_days"], a["att_hours"], a["att_avg_hours"]), (2, 14.0, 7.0))
        f, _ = bi.parse_filters(OCT)
        rows = bi.staff_rows(f, {})
        self.assertNotIn("calls_total", rows[0])
        self.assertNotIn("att_days", rows[0])

    def test_single_staff_view_has_one_row(self):
        self.assertEqual([r["id"] for r in self.report(staff=str(self.b.pk))["staff"]], [self.b.pk])


@FAST
class EmptyDataTests(TestCase):
    def test_empty_database_reports_zeros_without_errors(self):
        f, _ = bi.parse_filters({"from": "2026-10-01", "to": "2026-10-31"})
        r = bi.build_report(f, {"calls": True, "attendance": True})
        k = r["kpis"]
        self.assertEqual((k["total_leads"], k["fu_total"], k["contacts_total"]), (0, 0, 0))
        self.assertIsNone(k["rates"]["approval_rate"])        # no decided leads: no rate, not 0% or 100%
        self.assertEqual(r["status"]["total"], 0)
        self.assertEqual(r["funnel"]["total"], 0)
        self.assertEqual(r["transitions"]["rows"], [])
        self.assertTrue(all(v == 0 for v in r["trend"]["values"]))
        self.assertIsNone(chartimg.donut([{"label": "x", "value": 0}]))
        self.assertIsNone(chartimg.line(["a"], [{"name": "s", "values": [0]}]))
        self.assertIsNone(chartimg.hbar([{"label": "x", "value": 0}]))


@FAST
class PermissionTests(Fixture):
    def login(self, user):
        c = Client()
        c.force_login(user)
        return c

    def urls(self):
        q = "?from=2026-10-01&to=2026-10-31"
        return [reverse("reports") + q, reverse("performance") + q, reverse("bi_data") + q, reverse("reports_export") + q + "&fmt=csv"]

    def test_anonymous_is_redirected_to_login(self):
        for u in self.urls():
            r = Client().get(u)
            self.assertEqual(r.status_code, 302, u)
            self.assertIn("login", r["Location"])

    def test_telecaller_is_forbidden_everywhere(self):
        c = self.login(person("tele", "telecaller"))
        for u in self.urls():
            self.assertEqual(c.get(u).status_code, 403, u)

    def test_admin_can_open_everything(self):
        c = self.login(self.admin)
        for u in self.urls()[:3]:
            self.assertEqual(c.get(u).status_code, 200, u)

    def test_viewer_role_sees_aggregates_but_cannot_export_record_level_data(self):
        viewer = person("viewer", custom_role("Analytics only", ["analytics_view"]))
        c = self.login(viewer)
        self.assertEqual(c.get(reverse("reports")).status_code, 200)
        r = c.get(reverse("reports_export"), {**OCT, "fmt": "csv", "sections": "leads"})
        self.assertEqual(r.status_code, 403)
        r = c.get(reverse("reports_export"), {**OCT, "fmt": "csv", "sections": "pending_followups"})
        self.assertEqual(r.status_code, 403)
        r = c.get(reverse("reports_export"), {**OCT, "fmt": "xlsx", "sections": "all"})
        self.assertEqual(r.status_code, 200)
        import openpyxl
        names = openpyxl.load_workbook(io.BytesIO(r.content)).sheetnames
        self.assertNotIn("Lead Records", names)               # "all" silently drops what the role may not export
        self.assertNotIn("Pending Follow-ups", names)

    def test_calls_and_attendance_columns_follow_their_own_permissions(self):
        viewer = person("viewer2", custom_role("Analytics only 2", ["analytics_view"]))
        r = self.login(viewer).get(reverse("bi_data"), {**OCT}).json()
        self.assertNotIn("calls_total", r["staff"][0])
        self.assertNotIn("att_days", r["staff"][0])
        r = self.login(self.admin).get(reverse("bi_data"), {**OCT}).json()
        self.assertIn("calls_total", r["staff"][0])

    def test_analytics_pages_all_render_for_admin(self):
        c = self.login(self.admin)
        for view in ("overview", "staff", "trends"):
            r = c.get(reverse("performance"), {**OCT, "view": view})
            self.assertEqual(r.status_code, 200, view)
            self.assertContains(r, 'id="bi-data"')
        r = c.get(reverse("performance"), {**OCT, "view": "staff", "staff": self.a.pk})
        self.assertContains(r, "Individual performance")
        self.assertContains(r, "Combined leads + contacts table")      # the original table is still there

    def test_all_time_preset_restores_the_whole_history_view(self):
        r = self.login(self.admin).get(reverse("reports"), OCT)
        presets = dict(r.context["presets"])
        self.assertIn("All time", presets)
        self.assertIn("from=2026-09-15", presets["All time"])        # the earliest lead in the fixture

    def test_reports_page_has_filters_charts_kpis_and_export_buttons(self):
        r = self.login(self.admin).get(reverse("reports"), OCT)
        for needle in ('name="staff"', 'name="status"', 'name="source"', "Download PDF", "Download Word", "Download Excel",
                       "Download CSV", 'data-chart="status"', 'data-chart="trend"', 'data-chart="funnel"', 'data-chart="staff"',
                       "Total Leads", "Overdue Follow-ups", "Reset"):
            self.assertContains(r, needle)

    def test_data_feed_equals_page_data(self):
        c = self.login(self.admin)
        feed = c.get(reverse("bi_data"), OCT).json()
        page = c.get(reverse("reports"), OCT).context["report"]
        self.assertEqual(feed["kpis"], page["kpis"])
        self.assertEqual(feed["status"], page["status"])
        self.assertEqual(feed["staff"], page["staff"])


@FAST
@LOCMEM
class CacheAndPerformanceTests(Fixture):
    def test_cache_is_used_and_dropped_when_the_crm_changes(self):
        f, _ = bi.parse_filters(OCT)
        caps = {"calls": True}
        first = bi.build_report(f, caps)
        with CaptureQueriesContext(connection) as q:
            again = bi.build_report(f, caps)
        self.assertEqual(len(q), 0)                           # served from cache: no database work
        self.assertEqual(first, again)
        lead("Brand new", self.a, at(20), "new")
        self.assertEqual(bi.build_report(f, caps)["kpis"]["total_leads"], 9)    # invalidated by the save signal

    def test_followup_completion_invalidates_too(self):
        f, _ = bi.parse_filters(OCT)
        before = bi.build_report(f, {})["kpis"]["fu_completed"]
        activity("followup", "Follow-up marked done", self.a, at(21), self.l[0])
        self.assertEqual(bi.build_report(f, {})["kpis"]["fu_completed"], before + 1)

    def test_query_count_does_not_grow_with_staff(self):
        f, _ = bi.parse_filters(OCT)
        cache.clear()
        with CaptureQueriesContext(connection) as small:
            bi.build_report(f, {"calls": True, "attendance": True})
        for i in range(8):
            u = mk(f"extra{i}")
            lead(f"E{i}", u, at(11), "new")
        cache.clear()
        with CaptureQueriesContext(connection) as big:
            bi.build_report(f, {"calls": True, "attendance": True})
        self.assertEqual(len(small), len(big))                # no per-staff queries (no N+1)
        self.assertLess(len(big), 75)

    def test_cache_key_separates_filters_and_capabilities(self):
        f1, _ = bi.parse_filters(OCT)
        f2, _ = bi.parse_filters({**OCT, "status": "approved"})
        self.assertNotEqual(bi.build_report(f1, {})["kpis"]["total_leads"], bi.build_report(f2, {})["kpis"]["total_leads"])
        self.assertNotIn("calls_total", bi.build_report(f1, {})["staff"][0])
        self.assertIn("calls_total", bi.build_report(f1, {"calls": True})["staff"][0])


@FAST
class ExportTests(Fixture):
    def setUp(self):
        super().setUp()
        self.c = Client()
        self.c.force_login(self.admin)

    def get(self, fmt, **p):
        return self.c.get(reverse("reports_export"), {**OCT, "fmt": fmt, **p})

    # ---- CSV
    def csv_rows(self, section):
        r = self.get("csv", sections=section)
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/csv", r["Content-Type"])
        text = r.content.decode("utf-8-sig")
        return list(csv.reader(io.StringIO(text)))

    def test_csv_status_matches_database(self):
        rows = self.csv_rows("status")
        self.assertEqual(rows[0], ["Status", "Leads", "Share"])
        got = {r[0]: int(r[1]) for r in rows[1:]}
        db = {label: Lead.objects.filter(status=k, created_at__date__gte=datetime.date(2026, 10, 1),
                                         created_at__date__lte=datetime.date(2026, 10, 31)).count() for k, label in Lead.STATUS_CHOICES}
        self.assertEqual(got, db)

    def test_csv_leads_detail_round_trips_special_characters(self):
        rows = self.csv_rows("leads")
        self.assertEqual(len(rows) - 1, 8)
        names = [r[2] for r in rows[1:]]
        self.assertIn('A1 comma, "quote"', names)             # commas and quotes survive csv quoting
        self.assertIn("A3 हिन्दी नाम", names)                  # UTF-8 intact
        self.assertNotIn("=A2 HYPERLINK(1)", names)
        self.assertIn("'=A2 HYPERLINK(1)", names)             # formula injection neutralised

    def test_csv_utf8_bom_and_headers(self):
        r = self.get("csv", sections="summary")
        self.assertTrue(r.content.startswith(b"\xef\xbb\xbf"))
        self.assertIn("attachment", r["Content-Disposition"])
        self.assertRegex(r["Content-Disposition"], r'filename="growwex-summary-2026-10-01_to_2026-10-31-\d{8}-\d{4}\.csv"')
        self.assertIn("no-store", r["Cache-Control"])
        self.assertIn("private", r["Cache-Control"])
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")

    def test_csv_all_is_a_zip_of_parseable_csvs(self):
        r = self.get("csv", sections="all")
        z = zipfile.ZipFile(io.BytesIO(r.content))
        self.assertIn("summary.csv", z.namelist())
        self.assertIn("staff.csv", z.namelist())
        staff = list(csv.reader(io.StringIO(z.read("staff.csv").decode("utf-8-sig"))))
        by = {row[0]: row for row in staff[1:]}
        self.assertEqual(by["rahul"][1], "5")

    # ---- XLSX
    def test_xlsx_sheets_headers_values_formats(self):
        import openpyxl
        r = self.get("xlsx")
        self.assertEqual(r.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        for name in ("Summary", "Lead Status", "Staff Performance", "Follow-ups", "Lead Records"):
            self.assertIn(name, wb.sheetnames)
        ws = wb["Lead Status"]
        header = [c.value for c in ws[4]]
        self.assertEqual(header, ["Status", "Leads", "Share"])
        values = {ws.cell(row=r_, column=1).value: ws.cell(row=r_, column=2).value for r_ in range(5, 12)}
        self.assertEqual(values["Approved"], 3)
        self.assertEqual(ws.cell(row=5, column=3).number_format, "0.0%")
        self.assertTrue(ws.auto_filter.ref)
        self.assertGreater(ws.column_dimensions["A"].width, 10)
        self.assertEqual(ws.freeze_panes, "A5")
        recs = wb["Lead Records"]
        self.assertEqual(recs.max_row - 4, 8)                  # title rows + header, then 8 leads
        self.assertEqual(recs.cell(row=5, column=2).number_format, "dd/mm/yyyy")
        staff = wb["Staff Performance"]
        rahul = next(row for row in staff.iter_rows(min_row=5, values_only=True) if row[0] == "rahul")
        self.assertEqual(rahul[1], 5)
        self.assertEqual(rahul[9], 1)                          # approved
        self.assertTrue(any(img for img in wb["Summary"]._images))   # the real logo is on the Summary sheet

    # ---- DOCX
    def test_docx_structure_and_values(self):
        from docx import Document
        r = self.get("docx")
        self.assertEqual(r.status_code, 200)
        doc = Document(io.BytesIO(r.content))
        text = "\n".join(p.text for p in doc.paragraphs)
        self.assertIn("Business Performance Report", text)
        self.assertIn("01 Oct 2026 – 31 Oct 2026", text)
        headings = [p.text for p in doc.paragraphs if p.style.name.startswith("Heading")]
        for h in ("Executive summary", "Lead status distribution", "Staff performance", "Follow-up performance"):
            self.assertIn(h, headings)
        cell_text = [c.text for t in doc.tables for row in t.rows for c in row.cells]
        self.assertIn("Total leads", cell_text)
        total_idx = cell_text.index("Total leads")
        self.assertEqual(cell_text[total_idx + 1], "8")
        self.assertGreaterEqual(len(doc.inline_shapes), 3)                    # charts embedded
        header_xml = doc.sections[0].header._element.xml
        self.assertIn("pic:pic", header_xml)                                  # logo in the page header
        self.assertIn("PAGE", doc.sections[0].footer._element.xml)            # page-number field

    # ---- PDF
    def test_pdf_is_valid_has_pages_text_numbers_charts_and_logo(self):
        from pypdf import PdfReader
        r = self.get("pdf")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")
        rd = PdfReader(io.BytesIO(r.content))
        self.assertGreaterEqual(len(rd.pages), 2)
        text = "\n".join(p.extract_text() for p in rd.pages)
        self.assertIn("Business Performance Report", text)
        self.assertIn("Page 1 of", text)
        self.assertIn(f"of {len(rd.pages)}", text)
        self.assertIn("Total leads", text)
        self.assertIn("rahul", text)
        images = sum(len(p.images) for p in rd.pages)
        self.assertGreaterEqual(images, 4)                                    # logo + charts

    def test_sections_without_data_are_omitted_not_shown_empty(self):
        from pypdf import PdfReader
        import openpyxl
        p = {"from": "2026-01-01", "to": "2026-01-31"}      # nothing happened in January
        wb = openpyxl.load_workbook(io.BytesIO(self.get("xlsx", **p).content))
        self.assertEqual(wb.sheetnames[0], "Summary")
        self.assertNotIn("Lead Records", wb.sheetnames)
        self.assertNotIn("Lead Status", wb.sheetnames)
        note = [c.value for row in wb["Summary"].iter_rows() for c in row if c.value and "Not included" in str(c.value)]
        self.assertTrue(note)
        rd = PdfReader(io.BytesIO(self.get("pdf", **p).content))
        text = "\n".join(pg.extract_text() for pg in rd.pages)
        self.assertIn("Not included (no data in this selection)", text)
        self.assertNotIn("Lead status distribution", text.split("Not included")[0])

    def test_exports_respect_filters(self):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(self.get("xlsx", staff=str(self.b.pk), status="approved").content))
        recs = wb["Lead Records"]
        names = [row[2] for row in recs.iter_rows(min_row=5, values_only=True) if row[2]]
        self.assertEqual(sorted(names), ["B2", "B3"])
        r = self.get("csv", sections="summary", staff=str(self.b.pk), status="approved")
        rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        by = {row[0]: row[1] for row in rows[1:]}
        self.assertEqual(by["Total leads"], "2")

    def test_pending_followup_records(self):
        rows = self.csv_rows("pending_followups")
        by_name = {r[2]: r for r in rows[1:]}
        self.assertEqual(by_name["A4"][6], "Overdue")
        self.assertEqual(by_name["B2"][6], "Due today")
        self.assertEqual(by_name["B1"][6], "Upcoming")
        self.assertEqual(by_name["Fresh"][0], "Contact")

    # ---- validation / safety
    def test_invalid_parameters_never_produce_a_file(self):
        for params in ({"fmt": "exe"}, {"fmt": ""}, {"fmt": "csv", "sections": "nonsense"}, {"fmt": "csv", "sections": "../../etc/passwd"},
                       {"fmt": "csv", "from": "garbage"}, {"fmt": "csv", "staff": "999999"}, {"fmt": "pdf", "status": "evil"}):
            r = self.c.get(reverse("reports_export"), {**OCT, **params})
            self.assertEqual(r.status_code, 302, params)
            self.assertNotIn("attachment", r.get("Content-Disposition", ""))

    def test_export_is_audited_and_has_no_user_text_in_filename(self):
        r = self.get("csv", sections="summary", source="x\r\nSet-Cookie: a=b")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("Set-Cookie", r["Content-Disposition"])
        self.assertTrue(AuditLog.objects.filter(action="report_export").exists())

    def test_staff_cannot_download(self):
        c = Client()
        c.force_login(person("tele2", "telecaller"))
        for fmt in ("pdf", "docx", "xlsx", "csv"):
            self.assertEqual(c.get(reverse("reports_export"), {**OCT, "fmt": fmt}).status_code, 403, fmt)

    def test_export_values_equal_report_values(self):
        rep = self.report()
        rows = self.csv_rows("summary")
        by = {r[0]: r[1] for r in rows[1:]}
        self.assertEqual(int(by["Total leads"]), rep["kpis"]["total_leads"])
        self.assertEqual(int(by["Approved"]), rep["kpis"]["approved"])
        self.assertEqual(int(by["Follow-ups overdue"]), rep["kpis"]["fu_overdue"])
        self.assertEqual(by["Approval rate (approved of decided)"], "75.0%")


class ChartImageTests(TestCase):
    def test_chart_renderers_return_real_png_images(self):
        from PIL import Image
        png = chartimg.donut([{"label": "A", "value": 3}, {"label": "B", "value": 1}], "T")
        img = Image.open(io.BytesIO(png))
        self.assertEqual(img.format, "PNG")
        self.assertGreater(img.size[0], 600)
        colours = {c for _, c in (img.convert("RGB").getcolors(1_000_000) or [])}
        self.assertGreater(len(colours), 5)                                     # actually drawn, not blank
        self.assertTrue(chartimg.line(["a", "b"], [{"name": "s", "values": [1, 3]}]))
        self.assertTrue(chartimg.hbar([{"label": "x", "value": 4}]))
        self.assertTrue(chartimg.grouped_bars(["a"], [{"name": "s", "values": [2]}]))
