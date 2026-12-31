"""
Universal pagination: EVERY listing serves at most 10 records per page, enforced by the backend.

Run:  python manage.py test crm.tests_pagination_universal --settings=kota_money.settings_test

For each listing page this seeds 27 rows (pages of 10 / 10 / 7), tries to defeat the limit with per_page / page_size / limit / size /
all request parameters, then walks every page and checks: never more than 10 rows, last page short (no fake rows), the total count
is right, no record repeats or is skipped, and filters survive in the Prev/Next links. A source guard makes sure new modules cannot
bring their own page size. (Browser rendering of the pagers is NOT covered: that needs human UI sign-off.)
"""
import datetime
import pathlib
import re

from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import filters
from .models import (Activity, AuditLog, CallDevice, CallRecord, Contact, DocumentType, Holiday, ImportBatch, Lead, PrivilegedNumber, Role,
                     Segment, StaffProfile, TrustedDevice)
from .tests_performance import make_lead, make_user

User = get_user_model()
N = 27
EVASIONS = {"per_page": 200, "page_size": 500, "pagesize": 500, "limit": 1000, "size": 1000, "page_length": 1000, "all": 1}


class PaginateHelperTests(SimpleTestCase):
    def req(self, **params):
        return RequestFactory().get("/x/", params)

    def test_fixed_size_and_every_evasion_is_ignored(self):
        items = list(range(95))
        self.assertEqual(filters.PAGE_SIZE, 10)
        for key, value in EVASIONS.items():
            page = filters.paginate(self.req(**{key: value}), items)
            self.assertEqual(len(page.object_list), 10, key)
        self.assertEqual(len(filters.paginate(self.req(), items, per_page=200).object_list), 10)   # the old argument is ignored too

    def test_last_page_is_short_and_nothing_is_invented(self):
        items = list(range(27))
        sizes = [len(filters.paginate(self.req(page=p), items).object_list) for p in (1, 2, 3)]
        self.assertEqual(sizes, [10, 10, 7])
        self.assertEqual(filters.paginate(self.req(page=3), items).object_list, list(range(20, 27)))

    def test_bad_pages_fall_back_to_page_one(self):
        items = list(range(27))
        for bad in ("abc", "0", "-3", "99", "1.5", ""):
            self.assertEqual(filters.paginate(self.req(page=bad), items).number, 1, bad)

    def test_empty_list_is_one_empty_page(self):
        page = filters.paginate(self.req(), [])
        self.assertEqual((page.object_list, page.paginator.count), ([], 0))

    def test_size_parameters_never_reach_page_links(self):
        qs = filters.querystring_without(self.req(status="approved", per_page=200, limit=500, page=2), "page")
        self.assertIn("status=approved", qs)
        for key in EVASIONS:
            self.assertNotIn(key + "=", qs)

    def test_request_bodies_cannot_change_the_size(self):
        r = RequestFactory().post("/x/", {"per_page": 500, "page_size": 500})
        self.assertEqual(len(filters.paginate(r, list(range(50))).object_list), 10)


class SourceGuardTests(SimpleTestCase):
    """New modules must use crm.filters.paginate (or the shared PAGE_SIZE); a private page size would break the rule."""

    def test_no_private_paginators_or_page_sizes(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        offenders = []
        for app in ("crm", "engage", "tenancy"):
            for path in (root / app).rglob("*.py"):
                if "tests" in path.name or "migrations" in path.parts or path.name == "filters.py":
                    continue
                text = path.read_text(encoding="utf-8")
                if re.search(r"\bPaginator\(", text) and "PAGE_SIZE" not in text:
                    offenders.append(f"{path.relative_to(root)}: Paginator without the shared PAGE_SIZE")
                for m in re.finditer(r"paginate\([^)]*per_page\s*=\s*(\d+)", text):
                    if int(m.group(1)) != 10:
                        offenders.append(f"{path.relative_to(root)}: paginate(per_page={m.group(1)})")
                if re.search(r"request\.(GET|POST)\.get\(['\"](per_page|page_size|limit)['\"]", text):
                    offenders.append(f"{path.relative_to(root)}: reads a client page size")
        self.assertEqual(offenders, [])

    def test_templates_offer_no_page_size_choice(self):
        root = pathlib.Path(__file__).resolve().parent.parent / "templates"
        for path in root.rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("per_page=", text.replace("per_page=10", ""), str(path))
            self.assertNotRegex(text, r"(?i)<option[^>]*>\s*all\s*</option>") if "per-page" in text else None   # no "All" choice


@override_settings(ATTENDANCE_ENFORCED=False)
class ListingBase(TestCase):
    def setUp(self):
        self.admin = make_user("boss", StaffProfile.ROLE_ADMIN, is_superuser=True, is_staff=True)
        self.c = Client()
        self.c.force_login(self.admin)

    def walk(self, url, ids, params=None, key="page"):
        """Fetch every page (with page-size evasions in the query); returns (list of per-page id lists, total count)."""
        pages, total, n = [], None, 1
        while True:
            r = self.c.get(url, {**EVASIONS, **(params or {}), key: n})
            self.assertEqual(r.status_code, 200, url)
            page = r.context[key if key in r.context else "page"]
            got = list(ids(r))
            self.assertLessEqual(len(got), 10, f"{url} page {n} served {len(got)} rows")
            pages.append(got)
            total = page.paginator.count
            if not page.has_next():
                return pages, total
            n += 1

    def check(self, url, ids, expected_total=N, params=None, key="page"):
        pages, total = self.walk(url, ids, params, key)
        flat = [i for p in pages for i in p]
        self.assertEqual(total, expected_total, url)
        self.assertEqual([len(p) for p in pages], [10] * (expected_total // 10) + ([expected_total % 10] if expected_total % 10 else []), url)
        self.assertEqual(len(flat), len(set(flat)), f"{url}: a record repeated across pages")
        self.assertEqual(len(flat), expected_total, f"{url}: records were skipped")
        return pages


class RecordListings(ListingBase):
    def test_all_leads_search_sort_and_filters_survive_pagination(self):
        for i in range(N):
            make_lead(self.admin, i, status="approved" if i % 3 == 0 else "new")
        ids = lambda r: [l.pk for l in r.context["leads"]]  # noqa: E731
        self.check(reverse("all_leads"), ids)
        approved = [i for i in range(N) if i % 3 == 0]
        pages = self.check(reverse("all_leads"), ids, expected_total=len(approved), params={"status": "approved", "sort": "name"})
        self.assertEqual(len(pages), 1)
        r = self.c.get(reverse("all_leads"), {"q": "Cust", "status": "new", "per_page": 500})
        self.assertContains(r, "status=new")
        self.assertContains(r, "page=2")
        self.assertNotContains(r, "per_page=")

    def test_my_leads(self):
        for i in range(N):
            make_lead(self.admin, i)
        self.check(reverse("my_leads"), lambda r: [l.pk for l in r.context["leads"]])

    def test_contacts(self):
        for i in range(N):
            Contact.objects.create(name=f"Person {i:02d}", phone=f"98{i:08d}", phone_normalized=f"98{i:08d}")
        self.check(reverse("contacts"), lambda r: [c.pk for c in r.context["page"].object_list])

    def test_rows_fragment_is_also_capped(self):
        for i in range(N):
            make_lead(self.admin, i)
        r = self.c.get(reverse("all_leads"), {"rows": 1, "page": 3, "per_page": 500}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["X-Total-Count"], str(N))
        self.assertEqual(r["X-Next-Page-URL"], "")
        self.assertEqual(r.content.decode().count("<tr"), 7)

    def test_staff_list(self):
        for i in range(N - 1):
            make_user(f"member{i:02d}")
        self.check(reverse("staff_list"), lambda r: [s.pk for s in r.context["page"].object_list], expected_total=N)

    def test_audit_log(self):
        for i in range(N):
            AuditLog.objects.create(actor=self.admin, actor_name="boss", action="test_action", summary=f"entry {i}")
        total = AuditLog.objects.count()
        pages, count = self.walk(reverse("audit_log"), lambda r: [a.pk for a in r.context["logs"]])
        self.assertEqual(count, total)
        flat = [i for p in pages for i in p]
        self.assertEqual(len(flat), len(set(flat)))
        self.assertEqual(len(flat), total)
        r = self.c.get(reverse("audit_log"), {"action": "test_action", "per_page": 500})
        self.assertLessEqual(len(r.context["logs"]), 10)

    def test_followups_sections_and_waiting_list(self):
        today = timezone.localdate()
        for i in range(N):
            make_lead(self.admin, i, next_followup_date=today, followup_status="pending")
        for i in range(100, 100 + N):
            make_lead(self.admin, i, status=Lead.STATUS_DOCS_PENDING)
        r = self.c.get(reverse("followups"), {"per_page": 500})
        today_sec = next(s for s in r.context["sections"] if s["key"] == "today")
        self.assertEqual((len(today_sec["leads"]), today_sec["lead_count"]), (10, N))
        self.assertLessEqual(len(r.context["leads"]), 10)
        seen = set()
        for n in (1, 2, 3):
            sec = next(s for s in self.c.get(reverse("followups"), {"today_lp": n}).context["sections"] if s["key"] == "today")
            seen |= {l.pk for l in sec["leads"]}
        self.assertEqual(len(seen), N)

    def test_import_list(self):
        for i in range(N):
            ImportBatch.objects.create(code=f"IMP-{i:03d}", file_name="x.csv", uploaded_by=self.admin, status="completed", imported_count=1)
        self.check(reverse("import_list"), lambda r: [b.pk for b in r.context["page"].object_list])


class AdminListings(ListingBase):
    def test_calling_devices_privileged_numbers_and_calls(self):
        for i in range(N):
            CallDevice.objects.create(staff=self.admin, label=f"dev{i}")
            PrivilegedNumber.objects.create(phone_number=f"90000{i:05d}", label=f"p{i}", created_by=self.admin)
        self.check(reverse("calling_devices"), lambda r: [d.pk for d in r.context["devices"]])
        self.check(reverse("calling_privileged_numbers"), lambda r: [n.pk for n in r.context["numbers"]])

    def test_calling_dashboard_recent_calls(self):
        for i in range(N):
            CallRecord.objects.create(staff=self.admin, phone_number=f"91000{i:05d}", direction="outgoing", status="answered", external_call_id=f"ext-{i}",
                                      started_at=timezone.now() - datetime.timedelta(minutes=i), duration_seconds=30)
        r = self.c.get(reverse("calling_dashboard"), {"range": "today", "per_page": 500})
        self.assertLessEqual(len(r.context["calls"]), 10)
        self.assertLessEqual(len(r.context["staff_rows"]), 10)

    def test_roles_documents_and_holidays(self):
        for i in range(N):
            Role.objects.create(key=f"extra-{i}", name=f"Extra {i}")
        pages, total = self.walk(reverse("role_list"), lambda r: [x.pk for x in r.context["roles"]])
        self.assertEqual(total, Role.objects.count())
        self.assertEqual(len({i for p in pages for i in p}), total)
        for i in range(N):
            DocumentType.objects.create(name=f"Doc {i}", sort_order=i)
        pages, total = self.walk(reverse("document_settings"), lambda r: [d.pk for d in r.context["docs"]])
        self.assertEqual(len({i for p in pages for i in p}), total)
        for i in range(N):
            Holiday.objects.create(name=f"H{i}", created_by=self.admin, start_date=datetime.date(2027, 1, 1) + datetime.timedelta(days=i),
                                   end_date=datetime.date(2027, 1, 1) + datetime.timedelta(days=i))
        r = self.c.get(reverse("holiday_list"), {"tab": "all", "per_page": 500})
        self.assertLessEqual(len(r.context["rows"]), 10)

    def test_segments(self):
        for i in range(N):
            Segment.objects.create(name=f"Seg {i}", created_by=self.admin)
        r = self.c.get(reverse("segment_list"), {"per_page": 500})
        self.assertEqual(r.status_code, 200)
        self.assertLessEqual(len(r.context["page"].object_list), 10)
        self.assertEqual(r.context["page"].paginator.count, N)

    def test_attendance_admin_pages(self):
        for i in range(N):
            u = make_user(f"att{i:02d}")
            TrustedDevice.objects.create(user=u, label=f"d{i}")
        r = self.c.get(reverse("staff_attendance"), {"per_page": 500})
        self.assertLessEqual(len(r.context["rows"]), 10)
        pages, total = self.walk(reverse("attendance_devices"), lambda r: [d.pk for d in r.context["devices"]])
        self.assertEqual(total, N)

    def test_activity_board_and_reports(self):
        for i in range(N):
            make_user(f"act{i:02d}")
        r = self.c.get(reverse("staff_activity"), {"per_page": 500})
        self.assertLessEqual(len(r.context["rows"]), 10)
        self.assertEqual(r.context["rows_page"].paginator.count, N)
        r = self.c.get(reverse("performance"), {"view": "staff", "per_page": 500})
        self.assertLessEqual(len(r.context["staff_page"].object_list), 10)
        self.assertLessEqual(len(r.context["legacy_page"].object_list), 10)
        r = self.c.get(reverse("document_analytics"), {"per_page": 500})
        self.assertLessEqual(len(r.context["r"]["staff_rows"]), 10)

    def test_requirements_settings(self):
        from .models import RequirementCategory
        for i in range(N):
            RequirementCategory.objects.create(name=f"Cat {i}", key=f"cat-{i}", sort_order=i)
        r = self.c.get(reverse("requirements_admin"), {"per_page": 500})
        self.assertLessEqual(len(r.context["blocks"]), 10)
        self.assertEqual(r.context["page"].paginator.count, RequirementCategory.objects.count())


class DetailPanels(ListingBase):
    def test_lead_timeline_panel_is_paged(self):
        lead = make_lead(self.admin, 1)
        for i in range(N):
            Activity.objects.create(lead=lead, kind="note", message=f"a{i}", actor=self.admin)
        seen = set()
        for n in (1, 2, 3):
            r = self.c.get(reverse("lead_lazy_panel", args=[lead.pk, "timeline"]), {"page": n, "per_page": 500})
            self.assertLessEqual(len(r.context["rows"]), 10)
            seen |= {a.pk for a in r.context["rows"]}
        self.assertEqual(len(seen), Activity.objects.filter(lead=lead).count())
