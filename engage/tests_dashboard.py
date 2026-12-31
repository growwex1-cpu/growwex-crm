"""
Engage AI Phase 02 (dashboard) tests.

NOT YET EXECUTED: written without a Django runtime. Run with
    python manage.py test engage --settings=kota_money.settings_test
Dates are derived from timezone.localdate() at call time so the tests agree with whatever clock the attendance test
helper installs.
"""
import datetime
from unittest import mock

from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from crm import access
from crm.models import Contact, ContactSegment, Segment

from . import dashboard, navigation as nav
from .tests import EngageBase

UNBUILT = ["email_campaigns", "emails_sent", "workflows_active", "automation_pending"]      # modules not built yet
WHATSAPP = ["whatsapp_total", "whatsapp_sent", "whatsapp_delivered", "whatsapp_failed"]      # Phase 03: provider registered


def aware(day, hour=12, minute=0):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour, minute)))


def mk_contact(name, day=None, hour=12, assigned=None):
    c = Contact.objects.create(name=name, current_assigned_to=assigned)
    if day is not None:
        Contact.objects.filter(pk=c.pk).update(created_at=aware(day, hour, 30))
    return c


class RangeTests(SimpleTestCase):
    today = datetime.date(2026, 11, 11)

    def r(self, **params):
        return dashboard.resolve_range(params, today=self.today)

    def test_presets(self):
        t = self.today
        self.assertEqual((self.r(range="today").start, self.r(range="today").end, self.r(range="today").days), (t, t, 1))
        self.assertTrue(self.r(range="today").hourly)
        self.assertEqual(self.r(range="7d").start, t - datetime.timedelta(days=6))
        self.assertEqual(self.r(range="30d").days, 30)
        self.assertEqual(len(self.r(range="today").buckets), 24)
        self.assertEqual(len(self.r(range="7d").buckets), 7)

    def test_default_and_garbage_fall_back_to_7_days_without_notice(self):
        self.assertEqual(self.r().key, "7d")
        self.assertEqual(self.r(range="nonsense").key, "7d")
        self.assertEqual(self.r(range="nonsense").notice, "")

    def test_custom_valid(self):
        r = self.r(range="custom", start="2026-11-01", end="2026-11-05")
        self.assertEqual((r.key, r.days, r.notice), ("custom", 5, ""))

    def test_custom_swapped(self):
        r = self.r(range="custom", start="2026-11-05", end="2026-11-01")
        self.assertEqual((r.start, r.end), (datetime.date(2026, 11, 1), datetime.date(2026, 11, 5)))
        self.assertIn("swapped", r.notice)

    def test_custom_invalid_falls_back_with_notice(self):
        for params in ({"start": "x", "end": "y"}, {"start": "2026-11-01"}, {}):
            r = self.r(range="custom", **params)
            self.assertEqual(r.key, "7d")
            self.assertIn("not valid", r.notice)

    def test_custom_future_start_rejected_and_future_end_clamped(self):
        self.assertEqual(self.r(range="custom", start="2026-12-01", end="2026-12-05").key, "7d")
        r = self.r(range="custom", start="2026-11-05", end="2026-12-30")
        self.assertEqual(r.end, self.today)
        self.assertIn("today", r.notice)

    def test_custom_limited_to_92_days(self):
        r = self.r(range="custom", start="2025-01-01", end="2026-11-11")
        self.assertEqual(r.days, dashboard.MAX_CUSTOM_DAYS)
        self.assertEqual(r.end, self.today)
        self.assertIn("limited", r.notice)

    def test_previous_period_is_equal_length_and_adjacent(self):
        r = self.r(range="7d")
        self.assertEqual(r.start_dt - r.prev_start_dt, datetime.timedelta(days=7))

    def test_nice_max(self):
        self.assertEqual(dashboard._nice_max(0), 0)
        self.assertEqual(dashboard._nice_max(3), 4)
        self.assertEqual(dashboard._nice_max(37), 50)
        self.assertEqual(dashboard._nice_max(101), 200)


class DashboardBase(EngageBase):
    def setUp(self):
        super().setUp()
        # New users start on the Sales Executive role, which already includes contacts_view. These tests model a member whose
        # ONLY permissions are the ones each test grants, so put the member on an empty custom role first.
        from django.contrib.auth.models import Group
        from crm import rbac
        from crm.models import Role
        group = Group.objects.create(name="crm-role:engage-test-empty")
        role = Role.objects.create(key="engage-test-empty", name="Empty (test)", group=group, is_active=True)
        rbac.apply_role(self.staff, role)
        self.staff = type(self.staff).objects.get(pk=self.staff.pk)

    def get(self, client=None, **params):
        return (client or self.admin_c).get(reverse("engage:overview"), params)

    @staticmethod
    def kpi(r, key):
        return next(k for k in r.context["kpis"] if k["key"] == key)

    @staticmethod
    def chart(r, key):
        return next(c for c in r.context["charts"] if c["key"] == key)


class AccessTests2(DashboardBase):
    def test_anonymous_redirected_and_member_without_permission_forbidden(self):
        from django.test import Client
        self.assertEqual(Client().get(reverse("engage:overview")).status_code, 302)
        self.assertEqual(self.staff_c.get(reverse("engage:overview")).status_code, 403)

    def test_dashboard_is_get_only(self):
        self.assertEqual(self.admin_c.post(reverse("engage:overview")).status_code, 405)

    def test_greeting_uses_first_name(self):
        c = self.login_staff_with("engage_view")
        r = self.get(c)
        self.assertIn("Rahul", r.context["page_title"])
        self.assertTrue(r.context["page_title"].startswith("Good "))


class EmptyDatabaseTests(DashboardBase):
    def test_empty_database_renders_honestly(self):
        r = self.get()
        self.assertEqual(r.status_code, 200)
        contacts = self.kpi(r, "contacts")
        self.assertEqual((contacts["state"], contacts["value"], contacts["delta"]), ("live", "0", None))
        for key in UNBUILT:
            k = self.kpi(r, key)
            self.assertEqual((k["state"], k["value"]), ("coming_soon", "\u2014"), key)
        for key in WHATSAPP:      # WhatsApp has a provider but is not configured: Not connected, never a number
            k = self.kpi(r, key)
            self.assertEqual((k["state"], k["value"]), ("not_connected", "\u2014"), key)
        self.assertEqual(r.context["activity"], [])
        self.assertEqual(self.chart(r, "audience")["message"], "No activity in this range.")
        self.assertNotContains(r, "NaN")

    def test_other_charts_are_never_faked(self):
        r = self.get()
        for key, _title, _sub, _icon, module_key in dashboard.CHART_DEFS:
            if key in ("audience", "whatsapp_activity"):
                continue
            ch = self.chart(r, key)
            # an unbuilt module is "coming soon"; a released module without a data provider for this chart is "not connected"
            expected = "coming_soon" if nav.MODULES[module_key].status == nav.PLANNED else "not_connected"
            self.assertEqual(ch["state"], expected, key)
            self.assertIsNone(ch["chart"], key)

    def test_kpi_order_matches_the_brief(self):
        r = self.get()
        self.assertEqual([k["key"] for k in r.context["kpis"]],
                         ["whatsapp_total", "whatsapp_sent", "whatsapp_delivered", "whatsapp_failed", "email_campaigns",
                          "emails_sent", "contacts", "workflows_active", "automation_pending"])


class KpiCalculationTests(DashboardBase):
    def test_total_added_and_delta(self):
        today = timezone.localdate()
        mk_contact("a", today); mk_contact("b", today)
        mk_contact("c", today - datetime.timedelta(days=10))   # previous 7-day window: today-13 .. today-7
        r = self.get(range="7d")
        k = self.kpi(r, "contacts")
        self.assertEqual(k["value"], "3")
        self.assertIn("2 added in range", k["note"])
        self.assertEqual(k["delta"]["pct"], 100)
        self.assertEqual(k["delta"]["text"], "+100% vs previous 7 days")

    def test_no_delta_without_previous_data(self):
        mk_contact("a", timezone.localdate())
        self.assertIsNone(self.kpi(self.get(range="7d"), "contacts")["delta"])

    def test_negative_delta(self):
        today = timezone.localdate()
        mk_contact("a", today)
        for i in range(3):
            mk_contact(f"p{i}", today - datetime.timedelta(days=9))
        self.assertEqual(self.kpi(self.get(range="7d"), "contacts")["delta"]["dir"], "down")

    def test_series_is_zero_filled_and_aligned(self):
        today = timezone.localdate()
        mk_contact("a", today); mk_contact("b", today - datetime.timedelta(days=3))
        ch = self.chart(self.get(range="7d"), "audience")["chart"]
        values = [row["value"] for row in ch["rows"]]
        self.assertEqual(len(values), 7)
        self.assertEqual(values[-1], 1)
        self.assertEqual(values[-4], 1)
        self.assertEqual(sum(values), 2)

    def test_today_filter_is_hourly(self):
        mk_contact("a", timezone.localdate(), hour=9)
        ch = self.chart(self.get(range="today"), "audience")["chart"]
        self.assertEqual(len(ch["rows"]), 24)
        self.assertEqual(next(r for r in ch["rows"] if r["label"] == "09:00")["value"], 1)

    def test_filters_change_numbers(self):
        today = timezone.localdate()
        old = today - datetime.timedelta(days=20)
        mk_contact("old", old)
        self.assertIn("0 added", self.kpi(self.get(range="7d"), "contacts")["note"])
        self.assertIn("1 added", self.kpi(self.get(range="30d"), "contacts")["note"])
        r = self.get(range="custom", start=old.isoformat(), end=old.isoformat())
        self.assertEqual(r.context["range"].key, "custom")
        self.assertIn("1 added", self.kpi(r, "contacts")["note"])

    def test_invalid_custom_range_shows_notice_not_error(self):
        r = self.get(range="custom", start="garbage", end="2026-01-01")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "not valid")


class ScopeAndPermissionTests(DashboardBase):
    def test_member_only_sees_contacts_visible_to_them_in_the_crm(self):
        today = timezone.localdate()
        mk_contact("mine", today, assigned=self.staff)
        mk_contact("someone elses", today)
        c = self.login_staff_with("engage_view", "contacts_view")
        self.assertEqual(access.visible_contacts(User_get(self.staff)).count(), 1)
        self.assertEqual(self.kpi(self.get(c), "contacts")["value"], "1")
        self.assertEqual(self.kpi(self.get(), "contacts")["value"], "2")    # admin sees all

    def test_member_without_contacts_permission_gets_no_numbers(self):
        mk_contact("x", timezone.localdate())
        c = self.login_staff_with("engage_view")
        r = self.get(c)
        k = self.kpi(r, "contacts")
        self.assertEqual((k["state"], k["value"]), ("restricted", "\u2014"))
        self.assertEqual(self.chart(r, "audience")["state"], "restricted")
        self.assertIsNone(self.chart(r, "audience")["chart"])
        self.assertEqual(r.context["activity"], [])
        self.assertNotContains(r, reverse("contacts"))

    def test_admin_only_modules_are_restricted_for_members(self):
        c = self.login_staff_with("engage_view")
        r = self.get(c)
        states = {m["label"]: m["state"] for s in r.context["module_sections"] for m in s["modules"]}
        self.assertEqual(states["WhatsApp Cloud API"], "restricted")
        self.assertEqual(states["Integrations"], "restricted")
        self.assertEqual(states["Settings"], "restricted")
        self.assertNotContains(r, "/engage/integrations/")
        self.assertNotContains(r, "/engage/settings/")
        ra = self.get()
        self.assertContains(ra, "/engage/integrations/")

    def test_module_overview_covers_the_whole_registry(self):
        r = self.get()
        mods = [m for s in r.context["module_sections"] for m in s["modules"]]
        self.assertEqual(len(mods), len(nav.MODULES))
        self.assertEqual(sorted(m["label"] for m in mods if m["state"] == "available"), ["Overview", "WhatsApp Cloud API"])
        self.assertEqual(sum(m["state"] == "coming_soon" for m in mods), len(nav.MODULES) - 2)

    def test_quick_actions(self):
        acts = {a["label"]: a for a in self.get().context["quick_actions"]}
        self.assertEqual(len(acts), 7)
        for label in ("Create WhatsApp campaign", "Create email campaign", "Open unified inbox", "Create workflow",
                      "Open integrations", "View analytics"):
            self.assertEqual((acts[label]["state"], acts[label]["url"]), ("coming_soon", ""), label)   # never a live link
        self.assertEqual(acts["Manage contacts (CRM)"]["url"], reverse("contacts"))
        member = {a["label"]: a for a in self.get(self.login_staff_with("engage_view")).context["quick_actions"]}
        self.assertEqual(member["Manage contacts (CRM)"]["state"], "restricted")
        self.assertEqual(member["Open integrations"]["state"], "restricted")
        self.assertEqual(member["Open integrations"]["url"], "")


def User_get(user):
    from django.contrib.auth import get_user_model
    return get_user_model().objects.get(pk=user.pk)


class RecentActivityTests(DashboardBase):
    def test_segment_creation_is_listed_with_actor_and_status(self):
        Segment.objects.create(name="Diwali leads", created_by=self.admin)
        r = self.get()
        item = r.context["activity"][0]
        self.assertIn("Diwali leads", item["description"])
        self.assertEqual(item["status"], "Active")
        self.assertEqual(item["actor"], self.admin.get_username())
        self.assertContains(r, "Diwali leads")

    def test_activity_is_limited(self):
        for i in range(15):
            Segment.objects.create(name=f"seg {i}")
        self.assertEqual(len(self.get().context["activity"]), dashboard.ACTIVITY_LIMIT)

    def test_activity_follows_contacts_access(self):
        Segment.objects.create(name="Not mine")
        without = self.login_staff_with("engage_view")
        self.assertEqual(self.get(without).context["activity"], [])
        with_access = self.login_staff_with("engage_view", "contacts_view")
        self.assertEqual(self.get(with_access).context["activity"], [])       # has contact access but no contact in it


class SegmentVisibilityTests(DashboardBase):
    def setUp(self):
        super().setUp()
        self.mine = Segment.objects.create(name="Mine seg", created_by=self.admin)
        self.other = Segment.objects.create(name="Other seg", created_by=self.admin)
        c = mk_contact("mine", assigned=self.staff)
        ContactSegment.objects.create(contact=c, segment=self.mine)
        ContactSegment.objects.create(contact=mk_contact("theirs"), segment=self.other)

    def test_member_sees_only_segments_holding_their_contacts(self):
        c = self.login_staff_with("engage_view", "contacts_view")
        r = self.get(c)
        names = [a["description"] for a in r.context["activity"]]
        self.assertEqual(len(names), 1)
        self.assertIn("Mine seg", names[0])
        self.assertContains(r, "Mine seg")
        self.assertNotContains(r, "Other seg")
        self.assertIn("1 active segments", self.kpi(r, "contacts")["note"])

    def test_admin_sees_all_segments(self):
        r = self.get()
        self.assertEqual(len(r.context["activity"]), 2)
        self.assertIn("2 active segments", self.kpi(r, "contacts")["note"])

    def test_creator_is_hidden_from_non_managers_and_shown_to_managers(self):
        member = self.get(self.login_staff_with("engage_view", "contacts_view"))
        self.assertEqual(member.context["activity"][0]["actor"], "")
        self.assertNotContains(member, self.admin.get_username())
        self.assertTrue(all(a["actor"] for a in self.get().context["activity"]))

    def test_segment_manager_sees_all_segments_even_without_contacts_access(self):
        c = self.login_staff_with("engage_view", "segments_manage")
        r = self.get(c)
        self.assertEqual(len(r.context["activity"]), 2)
        self.assertEqual(self.kpi(r, "contacts")["state"], "restricted")      # contact numbers still withheld

    def test_segment_with_only_soft_deleted_contacts_is_hidden(self):
        Contact.objects.filter(name="mine").update(is_deleted=True)
        r = self.get(self.login_staff_with("engage_view", "contacts_view"))
        self.assertEqual(r.context["activity"], [])
        self.assertNotContains(r, "Mine seg")


class ModuleRegistryTests(DashboardBase):
    LABELS = ["Overview", "WhatsApp Cloud API", "WhatsApp Template Manager", "WhatsApp Campaigns",
              "CRM Follow-up Reminders", "WhatsApp Unified Inbox", "Email Marketing", "Email Inbox", "Rule-Based Chatbot",
              "Agentic AI", "Adaptive AI", "Knowledge Base", "Workflow Builder", "AI Workflow Generator",
              "Templates Library", "Analytics", "Integrations", "Settings"]

    def test_registry_matches_the_intended_modules_in_order(self):
        self.assertEqual([m.label for s in nav.SECTIONS for m in s.modules], self.LABELS)
        self.assertEqual([s.key for s in nav.SECTIONS], ["overview", "whatsapp", "email", "ai", "automation", "management"])

    def test_grouping(self):
        group = {s.key: [m.label for m in s.modules] for s in nav.SECTIONS}
        self.assertEqual(len(group["whatsapp"]), 5)
        self.assertEqual(group["email"], ["Email Marketing", "Email Inbox"])
        self.assertEqual(group["automation"], ["Workflow Builder", "AI Workflow Generator", "Templates Library"])
        self.assertEqual(group["management"], ["Analytics", "Integrations", "Settings"])

    def test_every_registered_module_page_renders_and_is_not_functional(self):
        for m in nav.MODULES.values():
            if m.slug and m.status == nav.PLANNED:      # WhatsApp Cloud API has a real page since Phase 03
                r = self.admin_c.get(reverse("engage:module", kwargs={"slug": m.slug}))
                self.assertEqual(r.status_code, 200, m.slug)
                self.assertContains(r, "is planned")

    def test_preserved_phase01_routes_still_work(self):
        for slug in ("whatsapp-campaigns", "whatsapp-templates", "whatsapp-inbox", "email-campaigns", "email-inbox",
                     "chatbots", "agentic-ai", "adaptive-ai", "knowledge-base", "workflow-builder", "analytics",
                     "integrations", "settings"):
            self.assertEqual(self.admin_c.get(reverse("engage:module", kwargs={"slug": slug})).status_code, 200, slug)

    def test_retired_phase01_routes_redirect_instead_of_404(self):
        expected = {"email-templates": "/engage/email-campaigns/", "workflow-templates": "/engage/templates-library/",
                    "execution-history": "/engage/workflow-builder/", "contacts-audiences": "/engage/"}
        for old, new in expected.items():
            r = self.admin_c.get(reverse("engage:module", kwargs={"slug": old}))
            self.assertEqual((r.status_code, r["Location"]), (302, new), old)

    def test_redirects_do_not_bypass_login_or_permission(self):
        from django.test import Client
        url = reverse("engage:module", kwargs={"slug": "email-templates"})
        self.assertIn(reverse("login"), Client().get(url)["Location"])
        self.assertEqual(self.staff_c.get(url).status_code, 403)

    def test_admin_only_modules_unchanged(self):
        self.assertEqual({m.key for m in nav.MODULES.values() if m.perm == nav.MANAGE_PERM},
                         {"whatsapp-cloud-api", "integrations", "settings"})


class NoSampleDataTests(DashboardBase):
    def test_dashboard_never_renders_sample_numbers(self):
        html = self.get().content.decode()
        for sample in ("1,234", "12,843", "Sample"):
            self.assertNotIn(sample, html)


class MissingIntegrationTests(DashboardBase):
    def test_failing_kpi_provider_is_contained(self):
        def boom(user, rng):
            raise RuntimeError("provider down")
        with mock.patch.dict(dashboard.KPI_PROVIDERS, {"whatsapp_total": boom}):
            r = self.get()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.kpi(r, "whatsapp_total")["state"], "error")
        self.assertContains(r, "Unavailable")

    def test_failing_chart_provider_is_contained(self):
        def boom(user, rng):
            raise RuntimeError("down")
        with mock.patch.dict(dashboard.CHART_PROVIDERS, {"email_activity": boom}):
            r = self.get()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.chart(r, "email_activity")["state"], "error")

    def test_failing_activity_provider_is_contained(self):
        def boom(user, limit):
            raise RuntimeError("down")
        with mock.patch.object(dashboard, "ACTIVITY_PROVIDERS", [boom]):
            r = self.get()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["activity_failed"])
        self.assertContains(r, "temporarily unavailable")

    def test_registered_provider_shows_real_value_and_delta(self):
        with mock.patch.dict(dashboard.KPI_PROVIDERS, {"emails_sent": lambda u, rng: dashboard.KpiValue(120, 100)}):
            k = self.kpi(self.get(), "emails_sent")
        self.assertEqual((k["state"], k["value"], k["delta"]["pct"]), ("live", "120", 20))

    def test_registered_chart_provider_is_drawn(self):
        with mock.patch.dict(dashboard.CHART_PROVIDERS, {"email_activity": lambda u, rng: [1] * len(rng.buckets)}):
            ch = self.chart(self.get(range="7d"), "email_activity")
        self.assertEqual(ch["chart"]["total"], 7)

    def test_available_module_without_provider_is_not_connected(self):
        m = nav.Module("email-campaigns", "Email Marketing", "mail", "email-campaigns", nav.AVAILABLE)
        with mock.patch.dict(nav.MODULES, {"email-campaigns": m}):
            r = self.get()
        self.assertEqual(self.kpi(r, "emails_sent")["state"], "not_connected")
        self.assertContains(r, "Not connected")


class MalformedProviderTests(DashboardBase):
    def test_chart_provider_wrong_length_or_values_is_contained(self):
        for bad in ([1, 2], [-1] * 7, ["x"] * 7, None, "nope"):
            with mock.patch.dict(dashboard.CHART_PROVIDERS, {"email_activity": lambda u, rng, b=bad: b}):
                r = self.get(range="7d")
            self.assertEqual(r.status_code, 200, bad)
            if bad is not None:
                self.assertEqual(self.chart(r, "email_activity")["state"], "error", bad)

    def test_kpi_provider_returning_junk_is_contained(self):
        with mock.patch.dict(dashboard.KPI_PROVIDERS, {"emails_sent": lambda u, rng: "junk"}):
            r = self.get()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.kpi(r, "emails_sent")["state"], "error")

    def test_activity_provider_returning_junk_is_contained(self):
        with mock.patch.object(dashboard, "ACTIVITY_PROVIDERS", [lambda u, n: ["not an item", 5]]):
            r = self.get()
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["activity_failed"])


class PerformanceTests(DashboardBase):
    def test_query_count_does_not_grow_with_data(self):
        today = timezone.localdate()
        mk_contact("first", today); Segment.objects.create(name="first", created_by=self.admin)
        self.get()                                                      # warm caches (settings lookups)
        with CaptureQueriesContext(connection) as small:
            self.get()
        for i in range(24):
            mk_contact(f"c{i}", today - datetime.timedelta(days=i % 6))
        for i in range(9):
            Segment.objects.create(name=f"s{i}", created_by=self.admin)
        with CaptureQueriesContext(connection) as large:
            self.get()
        self.assertEqual(len(small), len(large), "dashboard query count must not depend on row counts (N+1)")
        self.assertLessEqual(len(large), 25)


class CrmRegressionTests(DashboardBase):
    def test_crm_pages_and_visibility_rules_are_untouched(self):
        mk_contact("mine", assigned=self.staff); mk_contact("other")
        self.login_staff_with("contacts_view")
        self.assertEqual(access.visible_contacts(User_get(self.staff)).count(), 1)
        self.assertEqual(self.admin_c.get(reverse("dashboard")).status_code, 200)
        self.assertEqual(self.admin_c.get(reverse("contacts")).status_code, 200)
