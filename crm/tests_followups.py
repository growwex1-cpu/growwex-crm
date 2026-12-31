"""
Run:  python manage.py test crm.tests_followups

Phase 2 + 3: follow-up status persistence (Lead form, Lead/Contact actions, bulk), Mark Done on Contacts,
completed follow-ups staying completed, dashboard Lead+Contact consistency, staff visibility, and the
terminal-status rule (Not Interested / rejected leave actionable queues; history is preserved).
"""
import datetime
import itertools

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import filters, followups, services
from .models import Activity, Contact, DocumentType, Lead, LeadDocument, StaffProfile

User = get_user_model()
FAST = override_settings(
    ATTENDANCE_ENFORCED=False,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
TODAY = timezone.localdate()
D = datetime.timedelta


def fmt(d):
    return d.strftime("%d/%m/%Y")


def mk(username, role=StaffProfile.ROLE_STAFF):
    u = User.objects.create_user(username=username, email=f"{username}@x.com", password="pw", first_name=username)
    p = u.staff_profile
    p.role = role
    p.save()
    return u


def login(u):
    c = Client()
    c.force_login(u)
    return c


_seq = itertools.count(1)


def lead(owner, name="L", days=0, fstatus=followups.PENDING, **kw):
    kw.setdefault("contact_number", f"9{next(_seq):09d}")
    return Lead.objects.create(customer_name=name, assigned_to=owner,
                               next_followup_date=TODAY + D(days) if days is not None else None,
                               followup_status=fstatus, **kw)


def contact(owner, name="C", days=0, fstatus=followups.PENDING, **kw):
    kw.setdefault("phone", f"8{next(_seq):09d}")
    return Contact.objects.create(name=name, current_assigned_to=owner,
                                  next_followup_date=TODAY + D(days) if days is not None else None,
                                  followup_status=fstatus, **kw)


class ScheduleStatusRuleTests(SimpleTestCase):
    d1, d2 = TODAY, TODAY + D(3)
    t1, t2 = datetime.time(10, 0), datetime.time(11, 0)

    def test_table(self):
        s = followups.schedule_status
        cases = [
            # (current, old_date, old_time, new_date, new_time) -> expected
            (("", None, None, self.d1, None), "pending"),                 # new follow-up
            (("", None, None, None, None), ""),                           # nothing scheduled
            (("pending", self.d1, None, None, None), ""),                 # cleared
            (("done", self.d1, None, None, None), ""),                    # cleared after done
            (("done", self.d1, None, self.d1, None), "done"),             # notes edited, same date -> stays done
            (("done", self.d1, self.t1, self.d1, self.t1), "done"),
            (("done", self.d1, None, self.d2, None), "pending"),          # new date -> explicit reschedule
            (("done", self.d1, self.t1, self.d1, self.t2), "pending"),    # new time -> explicit reschedule
            (("pending", self.d1, None, self.d1, None), "pending"),
            (("", self.d1, None, self.d1, None), "pending"),              # legacy blank + dated row saved via a follow-up form
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                self.assertEqual(s(*args), expected)


@FAST
class LeadFormFollowupTests(TestCase):
    def setUp(self):
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        self.c = login(self.admin)

    def payload(self, **over):
        data = {"customer_name": "Form Lead", "contact_number": "9333333333", "form_date": fmt(TODAY), "work_profile": "Salaried",
                "income": "50000", "requirement": "Personal loan", "loan_amount": "100000", "bank_calling": "HDFC",
                "status": "new", "reference_by_name": "boss", "assigned_to_name": "boss",
                "next_followup_date": "", "next_followup_time": "", "followup_notes": ""}
        data.update(over)
        return data

    @mock.patch("crm.views.send_lead_to_n8n", return_value=(True, ""))  # keep the test offline
    def test_create_with_follow_up_date_is_pending(self, _send):
        r = self.c.post(reverse("lead_create"), self.payload(next_followup_date=fmt(TODAY + D(2))))
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        l = Lead.objects.get(customer_name="Form Lead")
        self.assertEqual((l.next_followup_date, l.followup_status), (TODAY + D(2), "pending"))

    @mock.patch("crm.views.send_lead_to_n8n", return_value=(True, ""))
    def test_create_without_follow_up_stays_blank(self, _send):
        self.c.post(reverse("lead_create"), self.payload())
        self.assertEqual(Lead.objects.get(customer_name="Form Lead").followup_status, "")

    def test_edit_adds_a_date_and_it_appears_on_the_follow_ups_page(self):
        l = Lead.objects.create(customer_name="Form Lead", contact_number="9333333333", assigned_to=self.admin)
        self.c.post(reverse("lead_edit", args=[l.pk]), self.payload(next_followup_date=fmt(TODAY)))
        l.refresh_from_db()
        self.assertEqual(l.followup_status, "pending")
        self.assertContains(self.c.get(reverse("followups")), "Form Lead")

    def test_editing_unrelated_fields_keeps_a_done_follow_up_done(self):
        l = lead(self.admin, "Form Lead", days=-1, fstatus="done", contact_number="9333333333")
        self.c.post(reverse("lead_edit", args=[l.pk]),
                    self.payload(income="75000", followup_notes="edited note", next_followup_date=fmt(TODAY - D(1))))
        l.refresh_from_db()
        self.assertEqual((l.followup_status, l.income), ("done", "75000"))

    def test_changing_the_date_on_a_done_follow_up_reopens_it(self):
        l = lead(self.admin, "Form Lead", days=-1, fstatus="done", contact_number="9333333333")
        self.c.post(reverse("lead_edit", args=[l.pk]), self.payload(next_followup_date=fmt(TODAY + D(5))))
        l.refresh_from_db()
        self.assertEqual((l.followup_status, l.next_followup_date), ("pending", TODAY + D(5)))

    def test_clearing_the_date_clears_the_status(self):
        l = lead(self.admin, "Form Lead", days=2, contact_number="9333333333")
        self.c.post(reverse("lead_edit", args=[l.pk]), self.payload(next_followup_date=""))
        l.refresh_from_db()
        self.assertEqual((l.next_followup_date, l.followup_status), (None, ""))


@FAST
class LeadActionFollowupTests(TestCase):
    def setUp(self):
        self.staff = mk("sam")
        self.l = lead(self.staff, "Act Lead", days=-2)
        self.c = login(self.staff)

    def act(self, **data):
        return self.c.post(reverse("lead_action", args=[self.l.pk]), data)

    def test_done_then_saving_notes_with_same_date_stays_done(self):
        self.act(action="followup_done")
        self.l.refresh_from_db()
        self.assertEqual(self.l.followup_status, "done")
        self.act(action="followup", next_followup_date=fmt(self.l.next_followup_date), next_followup_time="", followup_notes="just notes")
        self.l.refresh_from_db()
        self.assertEqual((self.l.followup_status, self.l.followup_notes), ("done", "just notes"))

    def test_scheduling_a_new_date_reopens(self):
        self.act(action="followup_done")
        self.act(action="followup", next_followup_date=fmt(TODAY + D(4)), next_followup_time="", followup_notes="")
        self.l.refresh_from_db()
        self.assertEqual((self.l.followup_status, self.l.next_followup_date), ("pending", TODAY + D(4)))

    def test_completion_history_is_recorded(self):
        self.act(action="followup_done")
        self.assertTrue(Activity.objects.filter(lead=self.l, message__icontains="marked done").exists())

    def test_get_does_not_change_anything(self):
        self.c.get(reverse("lead_action", args=[self.l.pk]) + "?action=followup_done")
        self.l.refresh_from_db()
        self.assertEqual(self.l.followup_status, "pending")


@FAST
class ContactFollowupTests(TestCase):
    def setUp(self):
        self.staff = mk("sam")
        self.other = mk("olly")
        self.ct = contact(self.staff, "Ct One", days=-2)
        self.c = login(self.staff)

    def act(self, c=None, **data):
        return (c or self.c).post(reverse("contact_action", args=[self.ct.pk]), data)

    def test_detail_page_shows_mark_done_only_for_pending(self):
        html = self.c.get(reverse("contact_detail", args=[self.ct.pk])).content.decode()
        self.assertIn('value="followup_done"', html)
        self.act(action="followup_done")
        html = self.c.get(reverse("contact_detail", args=[self.ct.pk])).content.decode()
        self.assertNotIn('value="followup_done"', html)
        self.assertIn("Follow-up completed", html)

    def test_mark_done_sets_done_logs_history_and_leaves_queue(self):
        self.act(action="followup_done")
        self.ct.refresh_from_db()
        self.assertEqual(self.ct.followup_status, "done")
        self.assertTrue(Activity.objects.filter(contact=self.ct, message__icontains="marked done").exists())
        self.assertEqual(followups.actionable(Contact.objects.filter(pk=self.ct.pk)).count(), 0)

    def test_saving_notes_or_status_does_not_reopen_a_done_follow_up(self):
        self.act(action="followup_done")
        d = fmt(self.ct.next_followup_date)
        self.act(action="update", status="contacted", notes="n", next_followup_date=d, next_followup_time="", followup_notes="edited")
        self.ct.refresh_from_db()
        self.assertEqual((self.ct.followup_status, self.ct.status, self.ct.followup_notes), ("done", "contacted", "edited"))

    def test_explicitly_scheduling_a_new_date_reopens(self):
        self.act(action="followup_done")
        self.act(action="update", status="contacted", notes="", next_followup_date=fmt(TODAY + D(3)), next_followup_time="", followup_notes="")
        self.ct.refresh_from_db()
        self.assertEqual((self.ct.followup_status, self.ct.next_followup_date), ("pending", TODAY + D(3)))

    def test_cannot_mark_another_staffs_contact_done(self):
        r = self.act(c=login(self.other), action="followup_done")
        self.assertIn(r.status_code, (403, 404))
        self.ct.refresh_from_db()
        self.assertEqual(self.ct.followup_status, "pending")

    def test_get_does_not_mark_done(self):
        self.c.get(reverse("contact_action", args=[self.ct.pk]) + "?action=followup_done")
        self.ct.refresh_from_db()
        self.assertEqual(self.ct.followup_status, "pending")

    def test_constants_match_shared_rules(self):
        self.assertEqual((Contact.FOLLOWUP_PENDING, Contact.FOLLOWUP_DONE, Lead.FOLLOWUP_PENDING, Lead.FOLLOWUP_DONE),
                         (followups.PENDING, followups.DONE, followups.PENDING, followups.DONE))


@FAST
class BulkFollowupTests(TestCase):
    def test_bulk_sets_pending_for_leads_and_contacts(self):
        u = mk("sam")
        l = Lead.objects.create(customer_name="B", contact_number="9444444444", assigned_to=u)
        c = Contact.objects.create(name="B", phone="8444444444", current_assigned_to=u)
        services.bulk_set_followup(Lead, [l.pk], TODAY, None, "n", u)
        services.bulk_set_followup(Contact, [c.pk], TODAY, None, "n", u)
        l.refresh_from_db(); c.refresh_from_db()
        self.assertEqual((l.followup_status, c.followup_status), ("pending", "pending"))


@FAST
class DashboardConsistencyTests(TestCase):
    def setUp(self):
        self.sam, self.olly = mk("sam"), mk("olly")
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        # sam: 1 overdue lead, 1 today lead, 1 today contact, 1 overdue contact, 1 upcoming (3d) contact, 1 done lead
        lead(self.sam, "S Lead Overdue", days=-3)
        lead(self.sam, "S Lead Today", days=0)
        contact(self.sam, "S Contact Today", days=0)
        contact(self.sam, "S Contact Overdue", days=-1)
        contact(self.sam, "S Contact Soon", days=3)
        lead(self.sam, "S Lead Soon", days=2)
        lead(self.sam, "S Lead Done", days=-1, fstatus="done")
        # olly: must never leak into sam's numbers
        lead(self.olly, "O Lead", days=-5)
        contact(self.olly, "O Contact", days=0)

    def ctx(self, user):
        return login(user).get(reverse("dashboard")).context

    def stat(self, ctx, label):
        return {s["label"]: s["value"] for s in ctx["stats"]}[label]

    def test_staff_cards_widget_and_followups_page_agree_and_include_contacts(self):
        ctx = self.ctx(self.sam)
        self.assertEqual(self.stat(ctx, "Today's Follow-ups"), 2)      # 1 lead + 1 contact
        self.assertEqual(self.stat(ctx, "Overdue Follow-ups"), 2)      # 1 lead + 1 contact
        names = [i["name"] for i in ctx["due_followups"]]
        self.assertEqual(sorted(names), sorted(["S Lead Overdue", "S Lead Today", "S Contact Today", "S Contact Overdue"]))
        self.assertEqual({i["kind"] for i in ctx["due_followups"]}, {"lead", "contact"})
        self.assertEqual((ctx["fu_today"], ctx["fu_overdue"]), (2, 2))
        due_kpi = next(k for k in ctx["kpis"] if k["key"] == "followups")
        self.assertEqual(due_kpi["value"], len(ctx["due_followups"]))  # KPI == widget rows (4 <= widget limit of 6)
        self.assertEqual([i["name"] for i in ctx["upcoming_followups"]], ["S Lead Soon", "S Contact Soon"])  # soonest first

    def test_followups_page_sections_match_the_dashboard_numbers(self):
        page = login(self.sam).get(reverse("followups")).context["sections"]
        by_key = {s["key"]: s for s in page}
        self.assertEqual((by_key["today"]["lead_count"], by_key["today"]["contact_count"]), (1, 1))
        self.assertEqual((by_key["overdue"]["lead_count"], by_key["overdue"]["contact_count"]), (1, 1))
        self.assertEqual((by_key["upcoming"]["lead_count"], by_key["upcoming"]["contact_count"]), (1, 1))
        for s in page:  # counts equal the rows actually listed
            self.assertEqual(s["lead_count"], len(list(s["leads"])))
            self.assertEqual(s["contact_count"], len(list(s["contacts"])))

    def test_staff_never_sees_another_staffs_records(self):
        ctx = self.ctx(self.sam)
        listed = [i["name"] for i in ctx["due_followups"] + ctx["upcoming_followups"]]
        self.assertFalse([n for n in listed if n.startswith("O ")])
        page = login(self.sam).get(reverse("followups")).content.decode()
        self.assertNotIn("O Lead", page)
        self.assertNotIn("O Contact", page)

    def test_admin_sees_everything_and_numbers_agree(self):
        ctx = self.ctx(self.admin)
        pending = self.stat(ctx, "Pending Follow-ups")                 # leads + contacts, today + overdue, all staff
        self.assertEqual(pending, 6)                                   # sam: 4 (done lead and 3-day contact excluded) + olly: 2
        due_kpi = next(k for k in ctx["kpis"] if k["key"] == "followups")
        self.assertEqual(due_kpi["value"], pending)

    def test_widget_rows_render_with_correct_links(self):
        html = login(self.sam).get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("contact_detail", args=[Contact.objects.get(name="S Contact Today").pk]), html)
        self.assertIn(reverse("lead_detail", args=[Lead.objects.get(customer_name="S Lead Today").pk]), html)


@FAST
class TerminalStatusTests(TestCase):
    def setUp(self):
        self.sam = mk("sam")
        self.c = login(self.sam)

    def queue_names(self, ctx_key="due_followups"):
        return [i["name"] for i in self.c.get(reverse("dashboard")).context[ctx_key]]

    def page_names(self):
        out = []
        for s in self.c.get(reverse("followups")).context["sections"]:
            out += [l.customer_name for l in s["leads"]] + [c.name for c in s["contacts"]]
        return out

    def test_not_interested_lead_leaves_every_actionable_queue(self):
        l = lead(self.sam, "NI Lead", days=-1, interest=Lead.INTEREST_NOT_INTERESTED)
        lead(self.sam, "Live Lead", days=-1)
        self.assertEqual(self.queue_names(), ["Live Lead"])
        self.assertEqual(self.page_names(), ["Live Lead"])
        self.assertEqual(self.c.get(reverse("dashboard")).context["fu_overdue"], 1)
        listed = filters.filter_leads(Lead.objects.filter(assigned_to=self.sam), {"followup": "overdue"}, user=self.sam)
        self.assertEqual(listed.count(), 1)
        self.assertEqual(followups.actionable(Lead.objects.filter(pk=l.pk)).count(), 0)

    def test_rejected_application_leaves_queues_but_other_statuses_stay(self):
        lead(self.sam, "Rejected", days=-1, status=Lead.STATUS_REJECTED)
        lead(self.sam, "Approved", days=-1, status=Lead.STATUS_APPROVED)
        lead(self.sam, "Docs Pending", days=-1, status=Lead.STATUS_DOCS_PENDING)
        self.assertEqual(sorted(self.queue_names()), ["Approved", "Docs Pending"])
        self.assertEqual(sorted(self.page_names()), ["Approved", "Docs Pending"])

    def test_unreceived_documents_do_not_count_as_application_rejection(self):
        l = lead(self.sam, "Docs Missing", days=-1)
        dt = DocumentType.objects.create(name="PAN Card")
        LeadDocument.objects.create(lead=l, document_type=dt, received=False)
        self.assertEqual(self.queue_names(), ["Docs Missing"])

    def test_not_interested_contact_leaves_queue_converted_contact_is_unchanged(self):
        contact(self.sam, "NI Contact", days=0, status=Contact.STATUS_NOT_INTERESTED)
        contact(self.sam, "Interested Contact", days=0, status=Contact.STATUS_INTERESTED)
        self.assertEqual(self.queue_names(), ["Interested Contact"])
        self.assertEqual(self.page_names(), ["Interested Contact"])

    def test_marking_a_contact_not_interested_removes_it_and_changing_back_restores_it(self):
        ct = contact(self.sam, "Flip", days=-1)
        self.assertEqual(self.queue_names(), ["Flip"])
        self.c.post(reverse("contact_action", args=[ct.pk]), {"action": "update", "status": "not_interested", "notes": "",
                                                              "next_followup_date": fmt(ct.next_followup_date), "next_followup_time": "", "followup_notes": ""})
        self.assertEqual(self.queue_names(), [])
        ct.refresh_from_db()
        self.assertEqual((ct.followup_status, ct.next_followup_date), ("pending", TODAY - D(1)))  # stored data untouched
        self.c.post(reverse("contact_action", args=[ct.pk]), {"action": "update", "status": "contacted", "notes": "",
                                                              "next_followup_date": fmt(ct.next_followup_date), "next_followup_time": "", "followup_notes": ""})
        self.assertEqual(self.queue_names(), ["Flip"])

    def test_history_and_completed_follow_ups_are_preserved(self):
        l = lead(self.sam, "Hist", days=-1)
        self.c.post(reverse("lead_action", args=[l.pk]), {"action": "followup_done"})
        done_count = Activity.objects.filter(lead=l).count()
        l.refresh_from_db()
        Lead.objects.filter(pk=l.pk).update(status=Lead.STATUS_REJECTED)
        l.refresh_from_db()
        self.assertEqual((l.followup_status, l.next_followup_date), ("done", TODAY - D(1)))
        self.assertEqual(Activity.objects.filter(lead=l).count(), done_count)
        self.assertEqual(Lead.objects.filter(pk=l.pk).count(), 1)

    def test_pending_terminal_lead_keeps_its_stored_follow_up_for_history(self):
        l = lead(self.sam, "Stored", days=-1, interest=Lead.INTEREST_NOT_INTERESTED)
        l.refresh_from_db()
        self.assertEqual((l.followup_status, l.next_followup_date), ("pending", TODAY - D(1)))

    def test_list_filter_buckets_use_the_same_eligibility_as_the_dashboard(self):
        lead(self.sam, "NI", days=-1, interest=Lead.INTEREST_NOT_INTERESTED)
        lead(self.sam, "Rej", days=-1, status=Lead.STATUS_REJECTED)
        lead(self.sam, "Ok", days=-1)
        qs = Lead.objects.filter(assigned_to=self.sam)
        self.assertEqual(list(filters._followup_bucket(qs, "overdue").values_list("customer_name", flat=True)), ["Ok"])

    def test_staff_performance_followup_counts_exclude_terminal_records(self):
        from . import analytics
        lead(self.sam, "NI", days=-1, interest=Lead.INTEREST_NOT_INTERESTED)
        lead(self.sam, "Ok", days=-1)
        contact(self.sam, "CNI", days=-1, status=Contact.STATUS_NOT_INTERESTED)
        mine = next(r for r in analytics.staff_performance({}) if r["user"].pk == self.sam.pk)
        self.assertEqual(mine["followups"], 1)
