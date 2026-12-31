"""
Run:  python manage.py test crm.tests_dashboard_sparklines

Dashboard KPI sparklines must be REAL: every point is a count of stored rows, bucketed over the selected period.
These tests build leads/contacts on known dates and check the exact series, the 7D/30D/90D/12M handling, the
empty state, staff scoping, and that the shared eligibility rules (crm/followups.py) are used for "Follow-ups due".
"""
import datetime

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import dashboard_data
from .models import Contact, Lead, StaffProfile

User = get_user_model()
FAST = override_settings(ATTENDANCE_ENFORCED=False,
                         PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
TODAY = timezone.localdate()
D = datetime.timedelta


def mk(name, role=StaffProfile.ROLE_STAFF):
    u = User.objects.create_user(username=f"{name}@x.com", email=f"{name}@x.com", password="pw", first_name=name)
    p = u.staff_profile
    p.role = role
    p.save()
    return u


_n = [0]


def lead(owner, days_ago, status=Lead.STATUS_NEW, **kw):
    """A lead created `days_ago` days back (created_at is auto_now_add, so it is back-dated with an UPDATE)."""
    _n[0] += 1
    l = Lead.objects.create(customer_name=f"L{_n[0]}", contact_number=f"9{_n[0]:09d}", assigned_to=owner, status=status, **kw)
    Lead.objects.filter(pk=l.pk).update(created_at=timezone.now() - D(days=days_ago, hours=1))
    return l


def contact(owner, days_until, **kw):
    _n[0] += 1
    return Contact.objects.create(name=f"C{_n[0]}", phone=f"8{_n[0]:09d}", current_assigned_to=owner,
                                  next_followup_date=TODAY + D(days_until), followup_status="pending", **kw)


def kpi(ctx, key):
    return next(k for k in ctx["kpis"] if k["key"] == key)


class SparkPartsTests(SimpleTestCase):
    def test_flat_baseline_when_there_is_no_data(self):
        for series in ([], [0], [0, 0, 0, 0]):
            with self.subTest(series=series):
                s = dashboard_data.spark_parts(series)
                self.assertTrue(s["empty"])
                self.assertEqual(s["area"], "")
                ys = {pt.split(",")[1] for pt in s["points"].split()}
                self.assertEqual(len(ys), 1, "an empty series must be drawn as a flat line, never as a trend")

    def test_scaled_from_zero_to_the_max_so_the_shape_is_honest(self):
        s = dashboard_data.spark_parts([0, 5, 10], width=100, height=32, pad=3)
        ys = [float(pt.split(",")[1]) for pt in s["points"].split()]
        self.assertEqual(ys, [29.0, 16.0, 3.0])  # 0 -> bottom, max -> top, half -> middle
        self.assertEqual(s["values"], [0, 5, 10])
        self.assertFalse(s["empty"])

    def test_single_nonzero_point_is_not_stretched_into_a_trend(self):
        s = dashboard_data.spark_parts([0, 0, 4, 0, 0])
        ys = [float(pt.split(",")[1]) for pt in s["points"].split()]
        self.assertEqual((min(ys), ys.count(max(ys))), (3.0, 4))


@FAST
class KpiSparklineSeriesTests(TestCase):
    def setUp(self):
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        self.sam, self.olly = mk("sam"), mk("olly")
        # sam's leads, by age in days: 0 (today), 0, 1, 3 (approved), 3 (rejected), 10, 40
        lead(self.sam, 0)
        lead(self.sam, 0, status=Lead.STATUS_DOCS_PENDING)
        lead(self.sam, 1)
        lead(self.sam, 3, status=Lead.STATUS_APPROVED)
        lead(self.sam, 3, status=Lead.STATUS_REJECTED)
        lead(self.sam, 10, status=Lead.STATUS_APPROVED)
        lead(self.sam, 40, status=Lead.STATUS_APPROVED)
        lead(self.olly, 0)  # must never appear in sam's series

    def ctx(self, user, period="30"):
        c = Client()
        c.force_login(user)
        r = c.get(reverse("dashboard") + f"?period={period}")
        self.assertEqual(r.status_code, 200)
        return r.context

    def series(self, user, key, period="30"):
        return kpi(self.ctx(user, period), key)["sp"]["values"]

    def test_total_is_new_leads_per_day_and_ends_today(self):
        v = self.series(self.sam, "total", "30")
        self.assertEqual(len(v), 30)
        self.assertEqual((v[-1], v[-2], v[-4], v[-11], sum(v)), (2, 1, 2, 1, 6))  # the 40-day-old lead is outside 30D

    def test_active_excludes_approved_and_rejected(self):
        v = self.series(self.sam, "active", "30")
        self.assertEqual((v[-1], v[-2], v[-4], sum(v)), (2, 1, 0, 3))  # day -3 holds only approved + rejected

    def test_approved_counts_only_approved(self):
        v = self.series(self.sam, "approved", "30")
        self.assertEqual((v[-4], v[-11], sum(v)), (1, 1, 2))

    def test_period_filters_change_the_window_and_the_data(self):
        self.assertEqual(len(self.series(self.sam, "total", "7")), 7)
        self.assertEqual(sum(self.series(self.sam, "total", "7")), 5)       # 0,0,1,3,3 days old
        self.assertEqual(len(self.series(self.sam, "total", "90")), 90)
        self.assertEqual(sum(self.series(self.sam, "total", "90")), 7)      # now includes the 40-day-old lead
        self.assertEqual(len(self.series(self.sam, "total", "365")), 12)    # 12M = twelve calendar months
        self.assertEqual(sum(self.series(self.sam, "total", "365")), 7)

    def test_staff_series_only_count_their_own_leads_and_admin_sees_all(self):
        self.assertEqual(self.series(self.sam, "total")[-1], 2)
        self.assertEqual(self.series(self.olly, "total")[-1], 1)
        self.assertEqual(self.series(self.admin, "total")[-1], 3)

    def test_active_card_links_to_exactly_the_leads_it_counts(self):
        c = Client()
        c.force_login(self.sam)
        card = kpi(c.get(reverse("dashboard")).context, "active")
        self.assertEqual(card["qs"], "status=active")
        listed = c.get(reverse("my_leads") + "?status=active").context["total_count"]
        self.assertEqual(listed, card["value"])
        # an exact status still filters exactly as before
        self.assertEqual(c.get(reverse("my_leads") + "?status=approved").context["total_count"], 3)

    def test_headline_numbers_are_not_changed_by_the_sparkline_work(self):
        c = self.ctx(self.sam)
        self.assertEqual(kpi(c, "total")["value"], 7)
        self.assertEqual(kpi(c, "active")["value"], 3)     # new, docs_pending, new
        self.assertEqual(kpi(c, "approved")["value"], 3)

    def test_followups_due_series_uses_eligible_due_items_by_due_date(self):
        Lead.objects.filter(customer_name__in=[l.customer_name for l in Lead.objects.filter(assigned_to=self.sam)[:2]]).update(
            followup_status="pending", next_followup_date=TODAY - D(2))
        contact(self.sam, -2)                       # overdue contact, same day -> same bucket as the leads
        contact(self.sam, 0)                        # due today
        contact(self.sam, 3)                        # future: NOT due, must not be drawn
        contact(self.sam, -1, status=Contact.STATUS_NOT_INTERESTED)  # terminal: excluded
        c = self.ctx(self.sam)
        k = kpi(c, "followups")
        v = k["sp"]["values"]
        self.assertEqual((v[-3], v[-1], v[-2], sum(v)), (3, 1, 0, 4))
        self.assertEqual(k["value"], 4)             # the card number and the plotted backlog agree

    def test_followups_older_than_the_window_count_in_the_number_but_are_not_drawn(self):
        contact(self.sam, -20)
        k7 = kpi(self.ctx(self.sam, "7"), "followups")
        k90 = kpi(self.ctx(self.sam, "90"), "followups")
        self.assertEqual((k7["value"], sum(k7["sp"]["values"])), (1, 0))
        self.assertEqual((k90["value"], sum(k90["sp"]["values"])), (1, 1))

    def test_every_card_has_the_same_structure_and_a_caption(self):
        for k in self.ctx(self.sam)["kpis"]:
            self.assertEqual({"points", "area", "empty", "total", "values", "caption", "note"}, set(k["sp"]))
            self.assertTrue(k["sp"]["caption"])
            self.assertTrue(k["sub"])


@FAST
class EmptyAndFewRecordsTests(TestCase):
    def test_empty_database_shows_neutral_flat_sparklines_and_no_errors(self):
        admin = mk("boss", StaffProfile.ROLE_ADMIN)
        c = Client()
        c.force_login(admin)
        for period in ("7", "30", "90", "365"):
            r = c.get(reverse("dashboard") + f"?period={period}")
            self.assertEqual(r.status_code, 200)
            for k in r.context["kpis"]:
                with self.subTest(period=period, kpi=k["key"]):
                    self.assertEqual(k["value"], 0)
                    self.assertTrue(k["sp"]["empty"])
                    self.assertIn("No data", k["sp"]["caption"])
        html = r.content.decode()
        self.assertEqual(html.count('class="kpi-trend is-empty"'), 4)
        self.assertIn("No leads yet", html)

    def test_single_lead_draws_one_honest_peak(self):
        sam = mk("sam")
        lead(sam, 0)
        c = Client()
        c.force_login(sam)
        k = kpi(c.get(reverse("dashboard")).context, "total")
        self.assertFalse(k["sp"]["empty"])
        self.assertEqual((k["sp"]["values"][-1], k["sp"]["total"]), (1, 1))


@FAST
class DashboardRenderTests(TestCase):
    def test_page_renders_for_admin_and_staff_with_working_view_all_links(self):
        admin, sam = mk("boss", StaffProfile.ROLE_ADMIN), mk("sam")
        lead(sam, 2)
        for user in (admin, sam):
            c = Client()
            c.force_login(user)
            html = c.get(reverse("dashboard")).content.decode()
            self.assertIn(f'href="{reverse("followups")}"', html)
            self.assertIn(f'data-qa-open="{reverse("lead_create")}?embed=1"', html)
            target = reverse("all_leads") if user == admin else reverse("my_leads")
            self.assertIn(f'href="{target}"', html)
            self.assertEqual(c.get(target).status_code, 200)
            self.assertEqual(c.get(reverse("followups")).status_code, 200)

    def test_admin_team_card_links_to_analytics(self):
        admin = mk("boss", StaffProfile.ROLE_ADMIN)
        c = Client()
        c.force_login(admin)
        self.assertIn(f'href="{reverse("performance")}"', c.get(reverse("dashboard")).content.decode())

    def test_attention_panel_does_not_repeat_the_follow_up_or_top_source_items(self):
        sam = mk("sam")
        l = lead(sam, 5, source="Meta Ads")
        Lead.objects.filter(pk=l.pk).update(followup_status="pending", next_followup_date=TODAY - D(3))
        c = Client()
        c.force_login(sam)
        ctx = c.get(reverse("dashboard")).context
        self.assertTrue(any(i.get("url") == "followups" for i in ctx["insights"]))   # still generated (nothing removed)
        self.assertFalse(any(i.get("url") == "followups" for i in ctx["attention"]))  # but not repeated in this panel
        self.assertFalse(any(i["tone"] == "success" for i in ctx["attention"]))
        self.assertEqual([i["title"] for i in ctx["attention"] if "not contacted" in i["title"]], ["1 new lead not contacted"])

    def test_pipeline_rows_expose_a_bar_width_relative_to_the_largest_stage(self):
        sam = mk("sam")
        for _ in range(4):
            lead(sam, 1)
        lead(sam, 1, status=Lead.STATUS_APPROVED)
        c = Client()
        c.force_login(sam)
        bars = {s["code"]: s["bar"] for s in c.get(reverse("dashboard")).context["pipeline"]}
        self.assertEqual((bars["new"], bars["approved"], bars["rejected"]), (100, 25, 0))
