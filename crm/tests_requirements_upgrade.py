"""
Run:  python manage.py test crm.tests_requirements_upgrade --settings=kota_money.settings_test

Dynamic requirements: searchable catalogue, conditional fields, Amount / Calling On The Behalf Of, per-category Google
Sheet tab in the n8n payload, duplicate prevention, admin configuration, backward compatibility with the old form/API.
"""
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import catalog, lead_guard, requirements as rq, services
from .models import AuditLog, Lead, Requirement, RequirementCategory, RequirementField, StaffProfile
from .n8n_integration import build_sync_payload

User = get_user_model()

BASE = {
    "form_date": "27/09/2026", "customer_name": "Priya Verma", "contact_number": "9876543210", "work_profile": "Salaried",
    "income": "50000", "loan_amount": "2500000", "bank_calling": "HDFC Bank", "status": "new",
    "reference_by_name": "KotaMoney", "assigned_to_name": "Rahul", "email": "", "city": "Kota", "source": "", "interest": "",
}


def make_user(username, role=StaffProfile.ROLE_STAFF, **kw):
    user = User.objects.create_user(username, password="pw", **kw)
    profile, _ = StaffProfile.objects.get_or_create(user=user)
    profile.role = role
    profile.save()
    return user


def req(name):
    return Requirement.objects.get(name=name)


@override_settings(ATTENDANCE_ENFORCED=False)
class Base(TestCase):
    def setUp(self):
        self.admin = make_user("boss", StaffProfile.ROLE_ADMIN, is_superuser=True, is_staff=True)
        self.staff = make_user("rahul", first_name="Rahul")
        self.ac, self.c = Client(), Client()
        self.ac.force_login(self.admin)
        self.c.force_login(self.staff)

    def post_lead(self, requirement_name, client=None, **over):
        data = {**BASE, "requirement_ref": req(requirement_name).pk, **over}
        return (client or self.ac).post(reverse("lead_create"), data)


class SeedAndCatalogue(Base):
    def test_flyer_catalogue_seeded(self):
        self.assertEqual(RequirementCategory.objects.count(), 6)
        self.assertEqual(
            list(RequirementCategory.objects.order_by("sort_order").values_list("sheet_tab", flat=True)),
            ["Loans", "Insurance", "Property", "Investments", "Credit Cards", "Industrial & Business Planning"])
        for name in ("Home Loan", "Health Insurance", "Mutation (Namantaran)", "Mutual Funds", "HDFC Bank Credit Card",
                     "Business: GST Registration", "Industrial: Government Subsidy Scheme"):
            self.assertTrue(Requirement.objects.filter(name=name, is_active=True).exists(), name)

    def test_catalog_payload_has_conditional_fields_and_overrides(self):
        payload = rq.catalog_payload()
        home = next(r for r in payload["requirements"] if r["name"] == "Home Loan")
        keys = [f["key"] for f in home["fields"]]
        self.assertIn("property_value", keys)       # requirement-specific
        self.assertIn("cibil_score", keys)          # category-wide
        self.assertNotIn("vehicle_make_model", keys)
        self.assertEqual(sorted(c["key"] for c in payload["categories"]),
                         sorted(RequirementCategory.objects.values_list("key", flat=True)))

    def test_disabled_requirement_and_category_hidden(self):
        Requirement.objects.filter(name="Personal Loan").update(is_active=False)
        RequirementCategory.objects.filter(key="insurance").update(is_active=False)
        names = {r["name"] for r in rq.catalog_payload()["requirements"]}
        self.assertNotIn("Personal Loan", names)
        self.assertNotIn("Life Insurance", names)

    def test_page_renders_search_box_and_json(self):
        r = self.ac.get(reverse("lead_create"))
        self.assertContains(r, 'id="reqSearch"')
        self.assertContains(r, 'id="reqCatalog"')
        self.assertContains(r, "Calling On The Behalf Of")
        self.assertNotContains(r, "Bank Calling")
        self.assertNotContains(r, "Loan Amount")


class CreateLead(Base):
    def test_create_with_conditional_answers_sets_category_tab_and_extra_data(self):
        r = self.post_lead("Home Loan", df_property_value="7,500,000", df_home_loan_purpose="purchase", df_cibil_score="780")
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        lead = Lead.objects.get(customer_name="Priya Verma")
        self.assertEqual(lead.requirement, "Home Loan")
        self.assertEqual(lead.requirement_ref, req("Home Loan"))
        self.assertEqual(lead.requirement_category.key, "loans")
        self.assertEqual(lead.extra_data["property_value"]["value"], "7500000")
        self.assertEqual(lead.extra_data["home_loan_purpose"]["value"], "Purchase")      # canonical option text
        payload = build_sync_payload(lead, "created")
        self.assertEqual(payload["sheet_tab"], "Loans")
        self.assertEqual(payload["amount"], payload["loan_amount"])                       # new + legacy key
        self.assertEqual(payload["calling_on_behalf_of"], "HDFC Bank")
        self.assertEqual(payload["bank_calling"], "HDFC Bank")
        self.assertIn("Property Value: \u20b975,00,000", payload["details"])
        self.assertEqual(payload["sheet_row"]["Lead ID"], lead.display_id)
        self.assertEqual(payload["sheet_row"]["Amount"], payload["amount"])
        self.assertEqual(payload["sheet_row"]["Category"], "Loans")

    def test_each_category_routes_to_its_own_tab(self):
        cases = {"Life Insurance": "Insurance", "Mutual Funds": "Investments",
                 "SBI Credit Card": "Credit Cards", "Business: GST Registration": "Industrial & Business Planning",
                 "Mutation (Namantaran)": "Property"}
        for i, (name, tab) in enumerate(cases.items()):
            self.post_lead(name, customer_name=f"C{i}", contact_number=f"98760000{i:02d}", loan_amount="" if name.startswith(("Mutation", "Business: GST")) else "1000")
            lead = Lead.objects.get(customer_name=f"C{i}")
            self.assertEqual(build_sync_payload(lead, "created")["sheet_tab"], tab, name)

    def test_required_conditional_field_and_bad_values_block_the_save(self):
        r = self.post_lead("Property Buy / Sell", loan_amount="900000")      # buy_or_sell is required
        self.assertEqual(r.status_code, 200)
        self.assertIn("df_buy_or_sell", r.context["dynamic_errors"])
        self.assertFalse(Lead.objects.exists())
        r = self.post_lead("Property Buy / Sell", loan_amount="900000", df_buy_or_sell="Steal")
        self.assertIn("df_buy_or_sell", r.context["dynamic_errors"])
        r = self.post_lead("Home Loan", df_property_value="lots")
        self.assertIn("df_property_value", r.context["dynamic_errors"])
        r = self.post_lead("Motor Insurance", df_policy_expiry_date="31/02/2026")
        self.assertIn("df_policy_expiry_date", r.context["dynamic_errors"])
        self.assertFalse(Lead.objects.exists())

    def test_fields_of_other_requirements_are_ignored_not_stored(self):
        self.post_lead("Home Loan", df_vehicle_make_model="Swift", df_property_value="100")
        extra = Lead.objects.get().extra_data
        self.assertIn("property_value", extra)
        self.assertNotIn("vehicle_make_model", extra)

    def test_amount_and_calling_requirement_follow_the_requirement(self):
        self.assertEqual(self.post_lead("Home Loan", loan_amount="").status_code, 200)       # Amount required
        self.assertEqual(self.post_lead("Home Loan", bank_calling="").status_code, 200)      # Calling required
        self.assertFalse(Lead.objects.exists())
        r = self.post_lead("Mutation (Namantaran)", loan_amount="", bank_calling="")          # both optional
        self.assertEqual(r.status_code, 302)
        lead = Lead.objects.get()
        self.assertIsNone(lead.loan_amount)

    def test_server_ignores_a_tampered_requirement_name(self):
        self.post_lead("Home Loan", requirement="Totally Different")
        self.assertEqual(Lead.objects.get().requirement, "Home Loan")

    def test_must_choose_from_the_list(self):
        data = {**BASE, "requirement": "My own free text"}
        r = self.ac.post(reverse("lead_create"), data)
        self.assertEqual(r.status_code, 200)
        self.assertIn("requirement_ref", r.context["form"].errors)
        r = self.ac.post(reverse("lead_create"), {**BASE, "requirement_ref": "999999"})
        self.assertIn("requirement_ref", r.context["form"].errors)
        r = self.ac.post(reverse("lead_create"), {**BASE, "requirement_ref": "abc"})
        self.assertIn("requirement_ref", r.context["form"].errors)

    def test_legacy_client_posting_the_old_text_field_still_works(self):
        r = self.ac.post(reverse("lead_create"), {**BASE, "requirement": "Personal loan"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Lead.objects.get().requirement_ref, req("Personal Loan"))

    def test_disabled_requirement_cannot_be_chosen(self):
        Requirement.objects.filter(name="Home Loan").update(is_active=False)
        r = self.post_lead("Home Loan")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Lead.objects.exists())


class EditLead(Base):
    def make(self, name="Home Loan", **extra):
        self.post_lead(name, **extra)
        return Lead.objects.get(customer_name="Priya Verma")

    def edit(self, lead, name, **over):
        data = {**BASE, "requirement_ref": req(name).pk, **over}
        return self.ac.post(reverse("lead_edit", args=[lead.pk]), data)

    def test_changing_category_drops_old_answers_and_tracks_the_old_tab(self):
        lead = self.make(df_property_value="100")
        Lead.objects.filter(pk=lead.pk).update(sheet_tab="Loans")
        r = self.edit(lead, "Life Insurance", df_life_plan_type="Term")
        self.assertEqual(r.status_code, 302)
        lead.refresh_from_db()
        self.assertEqual(lead.requirement_category.key, "insurance")
        self.assertNotIn("property_value", lead.extra_data)
        payload = build_sync_payload(lead, "requirement")
        self.assertEqual(payload["sheet_tab"], "Insurance")
        self.assertEqual(payload["previous_sheet_tab"], "Loans")      # n8n removes the stale row

    def test_legacy_synced_lead_without_recorded_tab_still_gets_old_row_removed(self):
        lead = self.make()
        from django.utils import timezone
        Lead.objects.filter(pk=lead.pk).update(sheet_tab="", n8n_last_sync=timezone.now())
        self.edit(lead, "Life Insurance")
        lead.refresh_from_db()
        self.assertEqual(build_sync_payload(lead, "requirement")["previous_sheet_tab"], "Loans")

    def test_same_category_keeps_tab_and_no_move(self):
        lead = self.make()
        Lead.objects.filter(pk=lead.pk).update(sheet_tab="Loans")
        self.edit(lead, "Personal Loan")
        lead.refresh_from_db()
        self.assertEqual(build_sync_payload(lead, "requirement")["previous_sheet_tab"], "")

    def test_old_lead_with_free_text_requirement_can_be_edited_unchanged(self):
        lead = self.make()
        Lead.objects.filter(pk=lead.pk).update(requirement="Some old text", requirement_ref=None, requirement_category=None)
        r = self.ac.post(reverse("lead_edit", args=[lead.pk]), {**BASE, "requirement": "Some old text", "city": "Jaipur"})
        self.assertEqual(r.status_code, 302)
        lead.refresh_from_db()
        self.assertEqual((lead.requirement, lead.city), ("Some old text", "Jaipur"))
        self.assertIsNone(lead.requirement_ref)
        self.assertEqual(build_sync_payload(lead, "x")["sheet_tab"], "Loans")      # default tab for unlinked leads

    def test_answers_for_a_field_disabled_later_are_kept_on_same_requirement(self):
        lead = self.make(df_property_value="100", df_cibil_score="700")
        RequirementField.objects.filter(key="cibil_score", category__key="loans").update(is_active=False)
        self.edit(lead, "Home Loan", df_property_value="200")
        lead.refresh_from_db()
        self.assertEqual(lead.extra_data["cibil_score"]["value"], "700")
        self.assertEqual(lead.extra_data["property_value"]["value"], "200")

    def test_edit_page_prefills_conditional_values(self):
        lead = self.make(df_property_value="100")
        r = self.ac.get(reverse("lead_edit", args=[lead.pk]))
        self.assertEqual(r.context["dynamic_values"]["df_property_value"], "100")
        self.assertEqual(r.context["selected_requirement"], str(req("Home Loan").pk))


@override_settings(CRM_DUPLICATE_LEAD_GUARD=True)
class DuplicatePrevention(Base):
    def test_same_form_token_never_creates_two_leads(self):
        self.post_lead("Home Loan", create_token="tok-1")
        r = self.post_lead("Home Loan", create_token="tok-1", customer_name="Changed")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Lead.objects.count(), 1)

    def test_same_phone_and_requirement_asks_for_confirmation_then_allows(self):
        self.post_lead("Home Loan")
        r = self.post_lead("Home Loan", customer_name="Again")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["duplicates"]["leads"])
        self.assertEqual(Lead.objects.count(), 1)
        r = self.post_lead("Home Loan", customer_name="Again", confirm_duplicate="on")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Lead.objects.count(), 2)

    def test_different_requirement_or_phone_is_not_a_duplicate(self):
        self.post_lead("Home Loan")
        self.assertEqual(self.post_lead("Personal Loan", customer_name="B").status_code, 302)
        self.assertEqual(self.post_lead("Home Loan", customer_name="C", contact_number="9000000001").status_code, 302)

    def test_warning_never_names_a_lead_the_person_cannot_see(self):
        self.post_lead("Home Loan", client=self.ac)                         # created by admin, not visible to rahul
        visible, hidden = lead_guard.find_duplicates(self.staff, "9876543210", req("Home Loan"))
        self.assertEqual(visible, [])
        self.assertEqual(hidden, 1)

    @override_settings(CRM_DUPLICATE_LEAD_GUARD=False)
    def test_guard_can_be_switched_off(self):
        self.post_lead("Home Loan")
        self.assertEqual(self.post_lead("Home Loan", customer_name="Again").status_code, 302)


class SyncRecordsTab(Base):
    # settings_test sends new leads inline for the legacy suites, which really calls (and fails against) the .invalid n8n host and
    # pushes the retry a minute into the future, so the drain below finds nothing due. This test is about the queued path
    # (production default): the lead is queued, and the drain delivers it through the mocked webhook.
    @override_settings(CRM_LEAD_SYNC_INLINE_CREATE=False)
    def test_successful_sync_records_the_tab_for_later_moves(self):
        from . import lead_sync
        self.post_lead("Life Insurance")
        lead = Lead.objects.get()
        with mock.patch("crm.n8n_integration.requests.post") as post, \
                mock.patch("crm.settings_store.get_n8n_webhook_url", return_value="http://n8n.invalid/hook"):
            post.return_value = mock.Mock(status_code=200, raise_for_status=lambda: None)
            lead_sync.drain_due_events(limit=10)
        lead.refresh_from_db()
        self.assertEqual(lead.sheet_tab, "Insurance")


class AdminConfiguration(Base):
    def setUp(self):
        super().setUp()
        self.loans = RequirementCategory.objects.get(key="loans")

    def test_requires_permission(self):
        self.assertEqual(self.c.get(reverse("requirements_admin")).status_code, 403)
        self.assertEqual(self.ac.get(reverse("requirements_admin")).status_code, 200)

    def test_admin_adds_requirement_and_field_and_staff_see_it_immediately(self):
        self.ac.post(reverse("requirement_new"), {"category": self.loans.pk, "name": "Gold Loan", "name_hi": "", "aliases": "gold, jewellery",
                                                  "amount_required": "on", "calling_required": "on", "sort_order": 70, "is_active": "on"})
        gold = req("Gold Loan")
        r = self.ac.post(reverse("requirement_field_new"), {"category": self.loans.pk, "requirement": gold.pk, "label": "Gold Weight (grams)",
                                                            "field_type": "number", "required": "on", "sort_order": 10, "is_active": "on"})
        self.assertEqual(r.status_code, 302)
        field = RequirementField.objects.get(requirement=gold)
        self.assertEqual(field.key, "gold_weight_grams")
        self.assertEqual(self.post_lead("Gold Loan", client=self.c).context["dynamic_errors"], {"df_gold_weight_grams": "Gold Weight (grams) is required."})
        self.assertEqual(self.post_lead("Gold Loan", client=self.c, df_gold_weight_grams="25").status_code, 302)
        self.assertEqual(Lead.objects.get().extra_data["gold_weight_grams"]["label"], "Gold Weight (grams)")
        self.assertTrue(AuditLog.objects.filter(action="requirement_field_saved").exists())

    def test_validation_rules(self):
        base = {"category": self.loans.pk, "label": "Mode", "field_type": "select", "options": "Only one", "sort_order": 1, "is_active": "on"}
        self.assertIn("options", self.ac.post(reverse("requirement_field_new"), base).context["form"].errors)
        self.assertIn("sheet_column", self.ac.post(reverse("requirement_field_new"), {**base, "options": "A\nB", "sheet_column": "Amount"}).context["form"].errors)
        r = self.ac.post(reverse("requirement_new"), {"category": self.loans.pk, "name": "home loan", "sort_order": 1})
        self.assertIn("name", r.context["form"].errors)                                    # duplicate (case-insensitive)
        r = self.ac.post(reverse("requirement_category_new"), {"key": "x", "name": "X", "sheet_tab": "Bad/Tab", "sort_order": 1})
        self.assertIn("sheet_tab", r.context["form"].errors)

    def test_duplicate_field_key_in_same_scope_rejected(self):
        r = self.ac.post(reverse("requirement_field_new"), {"category": self.loans.pk, "label": "CIBIL Score", "field_type": "number", "sort_order": 1})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["form"].errors)

    def test_toggle_disables_without_deleting_history(self):
        self.post_lead("Home Loan", df_property_value="100")
        home = req("Home Loan")
        self.ac.post(reverse("requirement_toggle", args=["requirement", home.pk]))
        home.refresh_from_db()
        self.assertFalse(home.is_active)
        lead = Lead.objects.get()
        self.assertEqual(lead.requirement_ref_id, home.pk)
        self.assertEqual(self.ac.get(reverse("lead_edit", args=[lead.pk])).status_code, 200)        # old lead still editable

    def test_deleting_a_field_definition_keeps_answers_with_their_label(self):
        self.post_lead("Home Loan", df_property_value="100")
        RequirementField.objects.get(key="property_value", requirement=req("Home Loan")).delete()
        lead = Lead.objects.get()
        self.assertEqual(rq.detail_items(lead.extra_data)[0][0], "Property Value")

    def test_category_key_is_immutable_and_category_cannot_be_deleted_via_ui(self):
        self.ac.post(reverse("requirement_category_edit", args=[self.loans.pk]), {"key": "hacked", "name": "Loans", "sheet_tab": "Loans", "sort_order": 10, "is_active": "on"})
        self.loans.refresh_from_db()
        self.assertEqual(self.loans.key, "loans")
        self.assertEqual(self.c.post(reverse("requirement_toggle", args=["category", self.loans.pk])).status_code, 403)

    def test_sheet_column_for_a_field_appears_in_the_sheet_row(self):
        RequirementField.objects.filter(key="property_value", requirement=req("Home Loan")).update(sheet_column="Property Value")
        self.post_lead("Home Loan", df_property_value="100")
        row = build_sync_payload(Lead.objects.get(), "x")["sheet_row"]
        self.assertEqual(row["Property Value"], "\u20b9100")


class ExportsAndLabels(Base):
    def test_export_has_amount_and_category_columns(self):
        from . import exports
        headers = [h for h, _ in exports.lead_columns()]
        self.assertIn("Amount", headers)
        self.assertNotIn("Loan Amount", headers)
        self.assertEqual(headers[-3:], ["Category", "Calling On The Behalf Of", "Details"])
