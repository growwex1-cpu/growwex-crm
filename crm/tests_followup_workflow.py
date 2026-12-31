"""
Run:  python manage.py test crm.tests_followup_workflow --settings=kota_money.settings_test

Follow-up workflow across Leads AND Contacts: shared eligibility (Python twin == queryset rule), the atomic
Mark Done service + POST endpoint, completion audit, permissions, duplicate counting, and dashboard / page
count consistency. Complements crm/tests_followups.py (which stays as is).
"""
import itertools

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from . import followups, settings_store
from .models import Activity, Contact, Lead, StaffProfile
from .tests_followups import D, FAST, TODAY, contact, lead, login, mk

User = get_user_model()


def done_url(kind, pk):
    return reverse("followup_complete", args=[kind, pk])


@FAST
class EligibilityTwinTests(TestCase):
    """is_actionable() (used to show buttons) must agree with actionable_q() (used for counts) on every status."""

    def test_lead_matrix(self):
        sam = mk("sam")
        combos = itertools.product([s for s, _ in Lead.STATUS_CHOICES], ["", "interested", "not_interested"],
                                   ["", "pending", "done"], [0, None])
        for st, interest, fs, days in combos:
            lead(sam, "L", days=days, fstatus=fs, status=st, interest=interest)
        for obj in Lead.objects.all():
            self.assertEqual(followups.is_actionable(obj),
                             followups.actionable(Lead.objects.filter(pk=obj.pk)).exists(), (obj.status, obj.interest, obj.followup_status))

    def test_contact_matrix(self):
        sam = mk("sam")
        combos = itertools.product([s for s, _ in Contact.STATUS_CHOICES], ["", "pending", "done"], [0, None], [False, True])
        for st, fs, days, deleted in combos:
            contact(sam, "C", days=days, fstatus=fs, status=st, is_deleted=deleted)
        for obj in Contact.objects.all():
            self.assertEqual(followups.is_actionable(obj),
                             followups.actionable(Contact.objects.filter(pk=obj.pk)).exists(),
                             (obj.status, obj.followup_status, obj.is_deleted))

    def test_converted_and_deleted_contacts_are_not_actionable(self):
        sam = mk("sam")
        contact(sam, "Conv", days=-1, status=Contact.STATUS_CONVERTED)
        contact(sam, "Gone", days=-1, is_deleted=True)
        contact(sam, "Live", days=-1)
        names = list(followups.actionable(Contact.objects.all()).values_list("name", flat=True))
        self.assertEqual(names, ["Live"])


@FAST
class MarkDoneEndpointTests(TestCase):
    def setUp(self):
        self.sam, self.olly = mk("sam"), mk("olly")
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        self.ct = contact(self.sam, "Ct", days=-2)
        self.ld = lead(self.sam, "Ld", days=-2)
        self.c = login(self.sam)

    def test_contact_mark_done_persists_status_timestamp_and_actor(self):
        before = timezone.now()
        r = self.c.post(done_url("contact", self.ct.pk))
        self.assertEqual(r.status_code, 302)
        self.ct.refresh_from_db()
        self.assertEqual(self.ct.followup_status, "done")
        self.assertGreaterEqual(self.ct.last_contacted, before)
        self.assertEqual(self.ct.next_followup_date, TODAY - D(2))  # schedule itself is preserved
        act = Activity.objects.get(contact=self.ct, message__icontains="marked done")
        self.assertEqual(act.actor, self.sam)
        self.assertIn((TODAY - D(2)).strftime("%d/%m/%Y"), act.message)

    def test_lead_mark_done_via_same_endpoint(self):
        self.c.post(done_url("lead", self.ld.pk))
        self.ld.refresh_from_db()
        self.assertEqual(self.ld.followup_status, "done")
        self.assertEqual(Activity.objects.filter(lead=self.ld, message__icontains="marked done").count(), 1)

    def test_double_submit_completes_once_and_logs_once(self):
        r1 = self.c.post(done_url("contact", self.ct.pk), follow=True)
        stamp = Contact.objects.get(pk=self.ct.pk).last_contacted
        r2 = self.c.post(done_url("contact", self.ct.pk), follow=True)
        self.assertEqual(Activity.objects.filter(contact=self.ct, message__icontains="marked done").count(), 1)
        self.assertEqual(Contact.objects.get(pk=self.ct.pk).last_contacted, stamp)  # not overwritten
        self.assertIn("already marked done", " ".join(str(m) for m in r2.context["messages"]))
        self.assertIn("marked done", " ".join(str(m) for m in r1.context["messages"]))

    def test_service_outcomes(self):
        self.assertEqual(followups.complete(self.ct, self.sam), followups.COMPLETED)
        self.assertEqual(followups.complete(Contact.objects.get(pk=self.ct.pk), self.sam), followups.ALREADY_DONE)
        ni = contact(self.sam, "NI", days=-1, status=Contact.STATUS_NOT_INTERESTED)
        self.assertEqual(followups.complete(ni, self.sam), followups.NOT_ELIGIBLE)

    def test_cannot_complete_ineligible_records(self):
        ni = contact(self.sam, "NI", days=-1, status=Contact.STATUS_NOT_INTERESTED)
        rej = lead(self.sam, "Rej", days=-1, status=Lead.STATUS_REJECTED)
        self.c.post(done_url("contact", ni.pk))
        self.c.post(done_url("lead", rej.pk))
        ni.refresh_from_db(); rej.refresh_from_db()
        self.assertEqual((ni.followup_status, rej.followup_status), ("pending", "pending"))
        self.assertFalse(Activity.objects.filter(contact=ni).exists() or Activity.objects.filter(lead=rej).exists())

    def test_get_is_rejected_and_changes_nothing(self):
        self.assertEqual(self.c.get(done_url("contact", self.ct.pk)).status_code, 405)
        self.assertEqual(Contact.objects.get(pk=self.ct.pk).followup_status, "pending")

    def test_anonymous_is_redirected_to_login(self):
        r = Client().post(done_url("contact", self.ct.pk))
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])
        self.assertEqual(Contact.objects.get(pk=self.ct.pk).followup_status, "pending")

    def test_csrf_is_enforced(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.sam)
        self.assertEqual(strict.post(done_url("contact", self.ct.pk)).status_code, 403)
        self.assertEqual(Contact.objects.get(pk=self.ct.pk).followup_status, "pending")

    def test_other_staff_cannot_complete_and_cannot_tell_it_exists(self):
        r = login(self.olly).post(done_url("contact", self.ct.pk))
        self.assertEqual(r.status_code, 404)
        self.assertEqual(Contact.objects.get(pk=self.ct.pk).followup_status, "pending")

    def test_admin_can_complete_anyones(self):
        login(self.admin).post(done_url("contact", self.ct.pk))
        self.assertEqual(Contact.objects.get(pk=self.ct.pk).followup_status, "done")

    def test_visible_but_read_only_referrer_gets_403(self):
        settings_store.set_setting("referrer_keeps_access", "true")
        theirs = contact(self.olly, "Referred", days=-1, reference_by=self.sam)
        self.assertEqual(self.c.post(done_url("contact", theirs.pk)).status_code, 403)
        self.assertEqual(Contact.objects.get(pk=theirs.pk).followup_status, "pending")

    def test_unknown_kind_is_404(self):
        self.assertEqual(self.c.post(done_url("deal", 1)).status_code, 404)

    def test_next_redirect_is_local_only(self):
        r = self.c.post(done_url("contact", self.ct.pk), {"next": "https://evil.example/x"})
        self.assertEqual(r["Location"], reverse("followups"))
        ct2 = contact(self.sam, "Ct2", days=-1)
        r = self.c.post(done_url("contact", ct2.pk), {"next": reverse("dashboard")})
        self.assertEqual(r["Location"], reverse("dashboard"))

    def test_detail_page_actions_use_the_same_guard(self):
        url = reverse("contact_action", args=[self.ct.pk])
        self.c.post(url, {"action": "followup_done"})
        self.c.post(url, {"action": "followup_done"})
        self.assertEqual(Activity.objects.filter(contact=self.ct, message__icontains="marked done").count(), 1)


@FAST
class VisibilityAndButtonTests(TestCase):
    def setUp(self):
        self.sam, self.olly = mk("sam"), mk("olly")
        self.c = login(self.sam)

    def test_mark_done_shown_on_page_and_dashboard_for_contacts_and_leads(self):
        ct, ld = contact(self.sam, "CtRow", days=-1), lead(self.sam, "LdRow", days=0)
        for name in ("followups", "dashboard"):
            html = self.c.get(reverse(name)).content.decode()
            self.assertIn(done_url("contact", ct.pk), html, name)
            self.assertIn(done_url("lead", ld.pk), html, name)

    def test_no_button_for_ineligible_or_completed(self):
        ni = contact(self.sam, "NI", days=-1, status=Contact.STATUS_NOT_INTERESTED)
        dn = contact(self.sam, "Done", days=-1, fstatus="done")
        html = self.c.get(reverse("followups")).content.decode() + self.c.get(reverse("dashboard")).content.decode()
        self.assertNotIn(done_url("contact", ni.pk), html)
        self.assertNotIn(done_url("contact", dn.pk), html)

    def test_detail_pages_offer_button_only_when_eligible(self):
        ct = contact(self.sam, "Ct", days=-1)
        url = reverse("contact_detail", args=[ct.pk])
        self.assertIn('value="followup_done"', self.c.get(url).content.decode())
        Contact.objects.filter(pk=ct.pk).update(status=Contact.STATUS_NOT_INTERESTED)
        html = self.c.get(url).content.decode()
        self.assertNotIn('value="followup_done"', html)
        self.assertIn("on hold", html)
        ld = lead(self.sam, "Ld", days=-1, interest=Lead.INTEREST_NOT_INTERESTED)
        self.assertNotIn('value="followup_done"', self.c.get(reverse("lead_detail", args=[ld.pk])).content.decode())

    def test_widget_rows_carry_kind_identifier_status_owner_and_link(self):
        ct, ld = contact(self.sam, "CtRow", days=-1), lead(self.sam, "LdRow", days=-1)
        rows = {r["name"]: r for r in self.c.get(reverse("dashboard")).context["due_followups"]}
        self.assertEqual((rows["CtRow"]["kind"], rows["CtRow"]["ident"], rows["CtRow"]["status_label"]), ("contact", "", "Pending"))
        self.assertEqual((rows["LdRow"]["kind"], rows["LdRow"]["ident"]), ("lead", ld.display_id))
        self.assertEqual(rows["LdRow"]["owner"], self.sam)
        html = self.c.get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("contact_detail", args=[ct.pk]), html)
        self.assertIn(reverse("lead_detail", args=[ld.pk]), html)
        self.assertIn(ld.display_id, html)


@FAST
class CountConsistencyTests(TestCase):
    def setUp(self):
        self.sam, self.olly = mk("sam"), mk("olly")
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        lead(self.sam, "L-over", days=-4)
        lead(self.sam, "L-today", days=0)
        lead(self.sam, "L-soon", days=3)
        lead(self.sam, "L-done", days=-1, fstatus="done")
        lead(self.sam, "L-ni", days=-1, interest=Lead.INTEREST_NOT_INTERESTED)
        lead(self.sam, "L-rej", days=0, status=Lead.STATUS_REJECTED)
        contact(self.sam, "C-over", days=-2)
        contact(self.sam, "C-today", days=0)
        contact(self.sam, "C-soon", days=5)
        contact(self.sam, "C-ni", days=0, status=Contact.STATUS_NOT_INTERESTED)
        contact(self.sam, "C-conv", days=-1, status=Contact.STATUS_CONVERTED)
        contact(self.sam, "C-del", days=-1, is_deleted=True)
        contact(self.olly, "O-C", days=-1)
        lead(self.olly, "O-L", days=0)

    def test_due_today_overdue_upcoming_numbers(self):
        ctx = login(self.sam).get(reverse("dashboard")).context
        self.assertEqual((ctx["fu_today"], ctx["fu_overdue"]), (2, 2))
        kpi = next(k for k in ctx["kpis"] if k["key"] == "followups")
        self.assertEqual(kpi["value"], 4)  # today + overdue, leads AND contacts
        names = {r["name"] for r in ctx["due_followups"]}
        self.assertEqual(names, {"L-over", "L-today", "C-over", "C-today"})
        self.assertEqual({r["name"] for r in ctx["upcoming_followups"]}, {"L-soon", "C-soon"})

    def test_page_sections_equal_dashboard(self):
        c = login(self.sam)
        sections = {s["key"]: s for s in c.get(reverse("followups")).context["sections"]}
        self.assertEqual(sections["overdue"]["lead_count"] + sections["overdue"]["contact_count"], 2)
        self.assertEqual(sections["today"]["lead_count"] + sections["today"]["contact_count"], 2)
        self.assertEqual(sections["upcoming"]["lead_count"] + sections["upcoming"]["contact_count"], 2)
        listed = sum(len(s["leads"]) + len(s["contacts"]) for s in sections.values())
        self.assertEqual(listed, 6)

    def test_no_record_is_listed_or_counted_twice(self):
        ctx = login(self.sam).get(reverse("dashboard")).context
        keys = [(r["kind"], r["pk"]) for r in ctx["due_followups"] + ctx["upcoming_followups"]]
        self.assertEqual(len(keys), len(set(keys)))

    def test_completing_updates_counts_immediately(self):
        c = login(self.sam)
        ct = Contact.objects.get(name="C-over")
        c.post(done_url("contact", ct.pk))
        ctx = c.get(reverse("dashboard")).context
        self.assertEqual((ctx["fu_today"], ctx["fu_overdue"]), (2, 1))
        self.assertNotIn("C-over", {r["name"] for r in ctx["due_followups"]})

    def test_staff_never_see_others_and_admin_sees_all(self):
        self.assertNotIn("O-C", {r["name"] for r in login(self.sam).get(reverse("dashboard")).context["due_followups"]})
        admin_ctx = login(self.admin).get(reverse("dashboard")).context
        self.assertEqual((admin_ctx["fu_today"], admin_ctx["fu_overdue"]), (3, 3))

    def test_period_filter_does_not_change_the_due_total(self):
        c = login(self.sam)
        totals = set()
        for period in ("7", "30", "90", "365", "bogus"):
            ctx = c.get(reverse("dashboard"), {"period": period}).context
            totals.add(next(k for k in ctx["kpis"] if k["key"] == "followups")["value"])
        self.assertEqual(totals, {4})

    def test_not_interested_then_back_restores_by_persisted_state(self):
        c = login(self.sam)
        ct = Contact.objects.get(name="C-over")
        Contact.objects.filter(pk=ct.pk).update(status=Contact.STATUS_NOT_INTERESTED)
        self.assertEqual(c.get(reverse("dashboard")).context["fu_overdue"], 1)
        Contact.objects.filter(pk=ct.pk).update(status=Contact.STATUS_CONTACTED)
        self.assertEqual(c.get(reverse("dashboard")).context["fu_overdue"], 2)

    def test_completed_history_survives_a_later_exclusion(self):
        c = login(self.sam)
        ct = Contact.objects.get(name="C-over")
        c.post(done_url("contact", ct.pk))
        Contact.objects.filter(pk=ct.pk).update(status=Contact.STATUS_NOT_INTERESTED)
        ct.refresh_from_db()
        self.assertEqual((ct.followup_status, ct.next_followup_date), ("done", TODAY - D(2)))
        self.assertEqual(Activity.objects.filter(contact=ct, message__icontains="marked done").count(), 1)

    def test_query_count_does_not_grow_with_the_number_of_follow_ups(self):
        c = login(self.sam)
        c.get(reverse("dashboard")); c.get(reverse("followups"))  # warm caches / content types
        with CaptureQueriesContext(connection) as small:
            c.get(reverse("dashboard")); c.get(reverse("followups"))
        for i in range(40):
            lead(self.sam, f"BL{i}", days=-1)
            contact(self.sam, f"BC{i}", days=-1)
        with CaptureQueriesContext(connection) as big:
            c.get(reverse("dashboard")); c.get(reverse("followups"))
        self.assertEqual(len(big), len(small))
