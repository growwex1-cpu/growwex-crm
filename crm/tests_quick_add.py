"""Stage 7: mobile quick add reuses the real create views inside a drawer."""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from tenancy.context import organization_context
from tenancy.models import Organization

from .models import AssignmentHistory, AuditLog, Contact, Lead

User = get_user_model()
LEAD = {"form_date": "25/12/2026", "customer_name": "Neha Jain", "contact_number": "9876501234", "work_profile": "Salaried",
        "income": "50000", "requirement": "Home Loan", "loan_amount": "2500000", "bank_calling": "HDFC", "status": "new",
        "reference_by_name": "Office", "assigned_to_name": "Rahul", "create_token": "tok-lead-1"}
CONTACT = {"name": "Ravi Meena", "phone": "98765 11111", "status": "new", "create_token": "tok-contact-1"}


@override_settings(ATTENDANCE_ENFORCED=False, ORG_ADMIN_MFA_REQUIRED=False)
class QuickAddTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True)
        self.staff = User.objects.create_user("rahul", password="pw")
        self.c = Client()
        self.c.force_login(self.staff)
        self.lead_url = reverse("lead_create") + "?embed=1"
        self.contact_url = reverse("contact_create") + "?embed=1"

    def test_button_shows_on_crm_pages_only_with_permission(self):
        html = self.c.get(reverse("dashboard")).content.decode()
        self.assertIn("data-qa-open", html)
        self.assertNotIn("data-qa-open", self.c.get(reverse("lead_create")).content.decode())
        self.c.force_login(self.admin)
        self.assertNotIn("data-qa-open", self.c.get(reverse("engage:overview")).content.decode())

    def test_embedded_forms_have_no_chrome_and_only_same_origin_framing(self):
        for url in (self.lead_url, self.contact_url):
            r = self.c.get(url)
            self.assertContains(r, "data-qa-page")
            self.assertNotContains(r, 'class="sidebar"')
            self.assertEqual(r["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(self.c.get(reverse("lead_create"))["X-Frame-Options"], "DENY")
        self.assertEqual(self.c.get(reverse("dashboard") + "?embed=1")["X-Frame-Options"], "DENY")

    def test_add_lead_saves_once_with_history(self):
        for _ in range(2):                     # double submit of the same form
            r = self.c.post(self.lead_url, LEAD)
            self.assertContains(r, "data-qa-done")
        lead = Lead.objects.get()
        self.assertEqual((lead.assigned_to, lead.reference_by), (self.staff, self.staff))
        self.assertTrue(AuditLog.objects.filter(action="lead_created").exists())
        self.assertTrue(AssignmentHistory.objects.filter(lead=lead).exists())

    def test_staff_cannot_choose_the_assignee(self):
        self.c.post(self.lead_url, {**LEAD, "assigned_to_user": self.admin.pk})
        self.assertEqual(Lead.objects.get().assigned_to, self.staff)
        self.c.post(self.contact_url, {**CONTACT, "current_assigned_to": self.admin.pk})
        self.assertEqual(Contact.objects.get().current_assigned_to, self.staff)

    def test_add_contact_saves_once_even_on_a_confirmed_double_submit(self):
        data = {**CONTACT, "confirmed": "1"}
        for _ in range(2):
            self.assertContains(self.c.post(self.contact_url, data), "data-qa-done")
        self.assertEqual(Contact.objects.count(), 1)

    def test_invalid_submissions_show_errors_and_save_nothing(self):
        r = self.c.post(self.lead_url, {**LEAD, "contact_number": "12", "customer_name": ""})
        self.assertContains(r, "field-error")
        r = self.c.post(self.contact_url, {**CONTACT, "phone": "12"})
        self.assertContains(r, "Enter a valid contact number.")
        self.assertEqual((Lead.objects.count(), Contact.objects.count()), (0, 0))

    def test_old_short_number_can_still_be_edited(self):
        contact = Contact.objects.create(name="Old", phone="123", current_assigned_to=self.admin, reference_by=self.admin)
        self.c.force_login(self.admin)
        self.c.post(reverse("contact_edit", args=[contact.pk]), {"name": "Old renamed", "phone": "123", "status": "new"})
        contact.refresh_from_db()
        self.assertEqual(contact.name, "Old renamed")

    def test_duplicate_warning_hides_other_staffs_contact_name(self):
        Contact.objects.create(name="Secret Person", phone="9876511111", current_assigned_to=self.admin, reference_by=self.admin)
        r = self.c.post(self.contact_url, CONTACT)
        self.assertContains(r, "owned by someone else")
        self.assertNotContains(r, "Secret Person")

    def test_permissions_and_csrf(self):
        anonymous = Client().post(self.lead_url, LEAD)
        self.assertEqual(anonymous.status_code, 302)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        for url, data in ((self.lead_url, LEAD), (self.contact_url, CONTACT)):
            self.assertEqual(strict.post(url, data).status_code, 403)
        with mock.patch("crm.rbac.effective_codenames", return_value=set()):     # a role that holds nothing
            self.assertNotIn("data-qa-open", self.c.get(reverse("dashboard")).content.decode())
            self.assertEqual(self.c.post(self.lead_url, LEAD).status_code, 403)
            self.assertEqual(self.c.post(self.contact_url, CONTACT).status_code, 403)
        self.assertEqual((Lead.objects.count(), Contact.objects.count()), (0, 0))

    def test_other_organisation_records_and_staff_stay_invisible(self):
        other = Organization.objects.create(name="Other Org", slug="other-org")
        with organization_context(other):
            Contact.objects.create(name="Foreign Contact", phone="9876511111")
        r = self.c.post(self.contact_url, CONTACT)           # same phone elsewhere: no warning, saved here
        self.assertContains(r, "data-qa-done")
        self.assertNotContains(r, "Foreign Contact")
        mine = Organization.objects.get(memberships__user=self.staff)
        self.assertEqual(Contact.objects.get().organization_id, mine.pk)
        self.c.force_login(self.admin)
        page = self.c.get(self.lead_url + f"&from_contact=999999")
        self.assertEqual(page.status_code, 404)

    def test_desktop_create_still_redirects_to_the_record(self):
        r = self.c.post(reverse("lead_create"), LEAD)
        self.assertRedirects(r, reverse("lead_detail", args=[Lead.objects.get().pk]), fetch_redirect_response=False)
        r = self.c.post(reverse("contact_create"), CONTACT)
        self.assertRedirects(r, reverse("contact_detail", args=[Contact.objects.get().pk]), fetch_redirect_response=False)
