"""
Run:  python manage.py test crm.tests_performance --settings=kota_money.settings_test

Server-side behaviour of the performance work: lazy dashboard cards, 'Load more' rows for leads and contacts (filters,
permissions, no duplicates, out-of-range pages), deterministic contact ordering, cache invalidation, route classification.
(Browser behaviour - actual lazy loading, layout shift - is NOT covered here: see scripts/perf/browser_check.js.)
"""
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import cache_utils, views
from .models import AssignmentHistory, Contact, ImportBatch, Lead, StaffProfile

User = get_user_model()
FETCH = {"HTTP_X_REQUESTED_WITH": "fetch"}
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "perf-tests"}}


def make_user(username, role=StaffProfile.ROLE_STAFF, **kw):
    u = User.objects.create_user(username, password="pw", **kw)
    p, _ = StaffProfile.objects.get_or_create(user=u)
    p.role = role
    p.save()
    return u


def make_lead(owner, i, **kw):
    return Lead.objects.create(
        form_date="2026-09-01", customer_name=f"Cust {i:03d}", contact_number=f"90000{i:05d}", work_profile="Salaried", income="1",
        requirement="Home Loan", loan_amount=1000, bank_calling="HDFC", status=kw.pop("status", "new"),
        created_by=owner, assigned_to=owner, assigned_to_name=owner.username, **kw)


@override_settings(ATTENDANCE_ENFORCED=False)
class Base(TestCase):
    def setUp(self):
        self.admin = make_user("boss", StaffProfile.ROLE_ADMIN, is_superuser=True, is_staff=True)
        self.staff = make_user("rahul")
        self.other = make_user("amit")
        self.ac, self.sc = Client(), Client()
        self.ac.force_login(self.admin)
        self.sc.force_login(self.staff)


class DashboardWidgets(Base):
    def test_dashboard_ships_placeholders_not_the_two_admin_cards(self):
        ImportBatch.objects.create(code="IMP-1", file_name="x.csv", uploaded_by=self.admin, status="completed", imported_count=3)
        r = self.ac.get(reverse("dashboard"))
        self.assertNotIn("recent_imports", r.context)
        self.assertNotIn("recent_transfers", r.context)
        self.assertContains(r, reverse("dashboard_widget", args=["recent_imports"]))
        self.assertNotContains(r, "IMP-1")                       # filled in later, by the widget request
        self.assertNotContains(r, "chart.umd.js\" defer")        # Chart.js no longer a page script tag
        self.assertContains(r, 'id="chartLoader"')

    def test_staff_dashboard_has_no_admin_placeholders(self):
        self.assertNotContains(self.sc.get(reverse("dashboard")), "data-widget-url")

    def test_widget_returns_the_card_for_admins_only_and_is_never_cached(self):
        ImportBatch.objects.create(code="IMP-1", file_name="x.csv", uploaded_by=self.admin, status="completed", imported_count=3)
        r = self.ac.get(reverse("dashboard_widget", args=["recent_imports"]), **FETCH)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "IMP-1")
        self.assertIn("no-store", r["Cache-Control"])
        self.assertIn("private", r["Cache-Control"])
        self.assertEqual(self.sc.get(reverse("dashboard_widget", args=["recent_imports"]), **FETCH).status_code, 403)
        self.assertEqual(Client().get(reverse("dashboard_widget", args=["recent_imports"])).status_code, 302)

    def test_unknown_widget_is_404_and_empty_state_renders(self):
        self.assertEqual(self.ac.get(reverse("dashboard_widget", args=["secrets"]), **FETCH).status_code, 404)
        self.assertContains(self.ac.get(reverse("dashboard_widget", args=["recent_transfers"]), **FETCH), "No transfers yet")

    def test_transfer_card_lists_transfers(self):
        lead = make_lead(self.staff, 1)
        AssignmentHistory.objects.create(lead=lead, action="transfer", from_name="A", to_name="B")
        self.assertContains(self.ac.get(reverse("dashboard_widget", args=["recent_transfers"]), **FETCH), lead.display_id)


class LeadLoadMore(Base):
    def setUp(self):
        super().setUp()
        for i in range(1, 36):
            make_lead(self.staff, i, status="new" if i % 2 else "processing")
        make_lead(self.other, 99)                                 # someone else's lead

    def rows(self, client, query):
        return client.get(reverse("all_leads") + query, **FETCH)

    @staticmethod
    def ids(resp):
        import re
        return re.findall(r'<tr data-id="(\d+)"', resp.content.decode())

    def test_fragment_has_only_rows_headers_and_no_cache(self):
        r = self.rows(self.ac, "?per_page=10&page=2&rows=1")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("<html", r.content.decode())
        self.assertEqual(len(self.ids(r)), 10)
        self.assertEqual(r["X-Total-Count"], "36")
        self.assertEqual(r["X-Next-Page-URL"], "?page=3&rows=1")      # no client page size in the link: it is fixed at 10 by the server
        self.assertIn("no-store", r["Cache-Control"])

    def test_plain_navigation_with_rows_param_still_gets_a_full_page(self):
        r = self.ac.get(reverse("all_leads") + "?rows=1&page=2&per_page=10")
        self.assertIn("<html", r.content.decode())

    def test_walking_every_page_yields_every_lead_exactly_once(self):
        seen, url = [], "?per_page=10"
        first = self.ac.get(reverse("all_leads") + url)
        seen += self.ids(first)
        nxt = "?per_page=10&page=2&rows=1"
        while nxt:
            r = self.rows(self.ac, nxt)
            seen += self.ids(r)
            nxt = r["X-Next-Page-URL"]
        self.assertEqual(len(seen), 36)
        self.assertEqual(len(set(seen)), 36)

    def test_out_of_range_page_returns_nothing_and_no_next(self):
        r = self.rows(self.ac, "?per_page=10&page=99&rows=1")
        self.assertEqual(self.ids(r), [])
        self.assertEqual(r["X-Next-Page-URL"], "")

    def test_last_page_has_no_next_url(self):
        self.assertEqual(self.rows(self.ac, "?per_page=10&page=4&rows=1")["X-Next-Page-URL"], "")

    def test_filters_are_applied_to_the_loaded_rows_and_kept_in_the_next_url(self):
        # 17 of the 35 leads are "processing": with 10 rows per page there are two pages, so page 1 must point at page 2
        # AND keep the filter (the page size is fixed by the server; per_page is no longer a client choice).
        r = self.rows(self.ac, "?status=processing&page=1&rows=1")
        self.assertEqual(len(self.ids(r)), 10)
        self.assertIn("status=processing", r["X-Next-Page-URL"])
        self.assertIn("page=2", r["X-Next-Page-URL"])
        self.assertEqual(r["X-Total-Count"], str(Lead.objects.filter(status="processing").count()))

    def test_staff_only_ever_receive_leads_they_may_see(self):
        # per_page=50 is ignored (always 10 rows); walk every page the way the browser does and collect what was served
        ids, nxt = set(), "?per_page=50&page=1&rows=1"
        while nxt:
            r = self.rows(self.sc, nxt)
            self.assertLessEqual(len(self.ids(r)), 10)
            ids |= set(self.ids(r))
            nxt = r["X-Next-Page-URL"]
        self.assertEqual(ids, {str(p) for p in Lead.objects.filter(assigned_to=self.staff).values_list("pk", flat=True)})
        self.assertNotIn(str(Lead.objects.get(assigned_to=self.other).pk), ids)

    def test_anonymous_is_redirected_to_login(self):
        self.assertEqual(Client().get(reverse("all_leads") + "?rows=1", **FETCH).status_code, 302)

    def test_my_leads_has_no_load_more_button_but_the_rows_fragment_still_works(self):
        # "Load more" would stack more than 10 rows on screen, so the button is gone; Prev/Next are the only navigation
        self.assertNotContains(self.sc.get(reverse("my_leads") + "?per_page=10"), "data-load-more")
        r = self.sc.get(reverse("my_leads") + "?per_page=10&page=2&rows=1", **FETCH)
        self.assertEqual(r.status_code, 200)

    def test_list_page_still_has_normal_pagination_links_and_script(self):
        r = self.ac.get(reverse("all_leads") + "?per_page=10")
        self.assertContains(r, "page=2")
        self.assertNotContains(r, 'js/load_more.js" defer')   # the script tag is gone (only a comment mentions the file)

    def test_list_columns_deferred_are_real_fields(self):
        names = {f.name for f in Lead._meta.get_fields()}
        self.assertTrue(set(views._LEAD_LIST_DEFER) <= names)


class ContactLoadMore(Base):
    def setUp(self):
        super().setUp()
        for i in range(60):          # identical names on purpose: ordering by name alone is NOT deterministic
            Contact.objects.create(name="Same Name", phone=f"91000{i:05d}", city="Kota", current_assigned_to=self.staff, reference_by=self.staff)

    def test_sorting_by_a_non_unique_column_never_repeats_or_loses_a_record_across_pages(self):
        seen, nxt = [], "?per_page=10&sort=name&page=1&rows=1"
        while nxt:
            r = self.ac.get(reverse("contacts") + nxt, **FETCH)
            import re
            seen += re.findall(r'<tr data-id="(\d+)"', r.content.decode())
            nxt = r["X-Next-Page-URL"]
        self.assertEqual(len(seen), 60)
        self.assertEqual(len(set(seen)), 60)

    def test_delete_form_in_loaded_rows_returns_to_the_list_not_the_fragment_url(self):
        r = self.ac.get(reverse("contacts") + "?per_page=10&page=2&rows=1", **FETCH)
        self.assertNotIn("rows=1", r.content.decode().split('name="next"')[1].split(">")[0])
        self.assertIn('class="js-confirm"', r.content.decode())

    def test_contact_page_has_no_load_more_and_the_full_list_shows_data_ids(self):
        r = self.ac.get(reverse("contacts") + "?per_page=10")
        self.assertNotContains(r, "data-load-more")
        self.assertContains(r, 'data-id="')


@override_settings(CACHES=LOCMEM)
class CacheInvalidation(Base):
    def setUp(self):
        super().setUp()
        cache.clear()

    def test_new_lead_source_appears_in_the_filter_dropdown_immediately(self):
        make_lead(self.staff, 1, source="Facebook")
        self.assertEqual(views.lead_source_options(self.staff), ["Facebook"])       # now cached for 5 minutes
        make_lead(self.staff, 2, source="Walk-in")                                   # post_save bumps the namespace
        self.assertEqual(views.lead_source_options(self.staff), ["Facebook", "Walk-in"])

    def test_bump_is_atomic_and_increments_the_generation(self):
        cache_utils.bump("perf_ns")
        first = cache_utils._generation("perf_ns")
        cache_utils.bump("perf_ns")
        self.assertEqual(cache_utils._generation("perf_ns"), first + 1)

    def test_cached_values_are_keyed_per_user(self):
        calls = []
        cache_utils.cached("perf_ns", (self.staff.pk,), 60, lambda: calls.append(1) or "a")
        self.assertEqual(cache_utils.cached("perf_ns", (self.other.pk,), 60, lambda: "b"), "b")
        self.assertEqual(cache_utils.cached("perf_ns", (self.staff.pk,), 60, lambda: "z"), "a")
        cache_utils.bump("perf_ns")
        self.assertEqual(cache_utils.cached("perf_ns", (self.staff.pk,), 60, lambda: "fresh"), "fresh")


class Images(Base):
    def test_logo_is_eager_and_high_priority_never_lazy(self):
        html = self.ac.get(reverse("dashboard")).content.decode()
        logo = html[html.index('class="brand-logo"'):].split(">")[0]
        self.assertIn('loading="eager"', logo)
        self.assertIn('fetchpriority="high"', logo)
        self.assertNotIn('loading="lazy"', logo)
        self.assertIn('width="168"', logo)                    # intrinsic size kept: no layout shift
