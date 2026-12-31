"""API keys: organisation isolation, backward compatibility of the shared legacy key, and the safe retirement path."""
import json
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from crm.models import AutomationLog, Lead
from tenancy.apikeys import issue_key, org_from_api_key, revoke_keys
from tenancy.context import organization_context, platform_scope
from tenancy.models import Organization, OrganizationApiKey, PlatformAuditLog, PlatformSetting
from .tests_isolation import make_org

LEGACY = "legacy-shared-secret-value-123"


@override_settings(TENANCY_MODE="enforce", ATTENDANCE_ENFORCED=False, N8N_API_KEY=LEGACY)
class KeyBase(TestCase):
    tenancy_no_default_org = True

    def setUp(self):
        cache.clear()
        self.gw = Organization.objects.get(slug="growwex")
        self.a = make_org("Alpha", "alpha", "AL")
        self.b = make_org("Beta", "beta", "BE")
        self.key_a, self.key_b = issue_key(self.a), issue_key(self.b)

    def lead(self, key, phone="9777777777", **extra):
        body = {"customer_name": "API Lead", "contact_number": phone, "work_profile": "Salaried", "income": "1",
                "requirement": "Home Loan", "loan_amount": 1, "bank_calling": "X", **extra}
        return Client().post(reverse("api_lead_create"), data=json.dumps(body), content_type="application/json", HTTP_X_N8N_API_KEY=key)

    def org_of(self, phone):
        with platform_scope():
            return Lead.objects.get(contact_number=phone)


class IsolationTests(KeyBase):
    def test_each_key_resolves_to_exactly_one_organisation(self):
        from django.test import RequestFactory
        rf = RequestFactory()
        self.assertEqual(org_from_api_key(rf.get("/", HTTP_X_N8N_API_KEY=self.key_a)), self.a)
        self.assertEqual(org_from_api_key(rf.get("/", HTTP_X_N8N_API_KEY=self.key_b)), self.b)

    def test_leads_land_only_in_the_keys_organisation_whatever_the_body_says(self):
        r = self.lead(self.key_a, organization=self.b.pk, organization_id=self.b.pk, org=self.b.pk, organization_slug="beta")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(self.org_of("9777777777").organization_id, self.a.pk)

    def test_key_in_query_string_body_or_wrong_header_is_ignored(self):
        c = Client()
        self.assertEqual(c.post(reverse("api_lead_create") + f"?key={self.key_a}&api_key={self.key_a}", data="{}", content_type="application/json").status_code, 401)
        self.assertEqual(c.post(reverse("api_lead_create"), data=json.dumps({"api_key": self.key_a}), content_type="application/json").status_code, 401)
        self.assertEqual(c.post(reverse("api_lead_create"), data="{}", content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.key_a}").status_code, 401)

    def test_followup_pull_returns_only_the_callers_organisation(self):
        from django.contrib.auth import get_user_model
        U = get_user_model()
        for org, name in ((self.a, "ua"), (self.b, "ub")):
            with organization_context(org):
                owner = U.objects.create_user(name, password="pw", email=f"{name}@x.test")
                from django.utils import timezone
                Lead.objects.create(customer_name=f"Due {name}", contact_number="9" + str(abs(hash(name)) % 10**9).zfill(9), work_profile="x",
                                    income="1", assigned_to=owner, next_followup_date=timezone.localdate(), followup_status="pending")
        body = Client().get(reverse("api_automation_followups_due"), HTTP_X_N8N_API_KEY=self.key_a).content.decode()
        self.assertIn("Due ua", body)
        self.assertNotIn("Due ub", body)
        body = Client().get(reverse("api_automation_followups_due"), HTTP_X_N8N_API_KEY=self.key_b).content.decode()
        self.assertIn("Due ub", body)
        self.assertNotIn("Due ua", body)

    def test_ack_markers_are_per_organisation(self):
        payload = json.dumps({"ack_key": "followup-reminder:2026-12-17:1", "kind": "followup"})
        for key in (self.key_a, self.key_b):
            r = Client().post(reverse("api_automation_ack"), data=payload, content_type="application/json", HTTP_X_N8N_API_KEY=key)
            self.assertEqual(r.json(), {"ok": True, "already": False})          # B's identical key is NOT "already" because A used it
        stored = set(AutomationLog.objects.values_list("key", flat=True))
        self.assertEqual(stored, {f"o{self.a.pk}:followup-reminder:2026-12-17:1", f"o{self.b.pk}:followup-reminder:2026-12-17:1"})
        again = Client().post(reverse("api_automation_ack"), data=payload, content_type="application/json", HTTP_X_N8N_API_KEY=self.key_a)
        self.assertEqual(again.json(), {"ok": True, "already": True})            # idempotent within the SAME organisation

    def test_growwex_keeps_its_plain_ack_keys_and_cannot_be_spoofed_by_a_namespaced_key(self):
        payload = json.dumps({"ack_key": "sync-health:2026-12-17:abc", "kind": "sync_health"})
        Client().post(reverse("api_automation_ack"), data=payload, content_type="application/json", HTTP_X_N8N_API_KEY=LEGACY)
        self.assertTrue(AutomationLog.objects.filter(key="sync-health:2026-12-17:abc").exists())      # unchanged for existing data
        spoof = json.dumps({"ack_key": f"o{self.gw.pk}:sync-health:x", "kind": "sync_health"})
        r = Client().post(reverse("api_automation_ack"), data=spoof, content_type="application/json", HTTP_X_N8N_API_KEY=self.key_a)
        self.assertEqual(r.status_code, 400)                                      # only the two known key families are accepted

    def test_one_organisations_sync_health_acknowledgement_does_not_silence_anothers_alert(self):
        from crm.models import LeadSyncEvent
        for org in (self.a, self.b):
            with organization_context(org):
                lead = Lead.objects.create(customer_name="L", contact_number="9" + str(org.pk).zfill(9), work_profile="x", income="1")
                LeadSyncEvent.objects.create(lead=lead, lead_reference_id=lead.display_id, status=LeadSyncEvent.FAILED, attempts=5,
                                             last_error="boom", idempotency_key=f"lead-{lead.display_id}")
        h = Client().get(reverse("api_automation_sync_health"), HTTP_X_N8N_API_KEY=self.key_a).json()
        self.assertTrue(h["needs_alert"])
        Client().post(reverse("api_automation_ack"), data=json.dumps({"ack_key": h["ack_key"], "kind": "sync_health"}),
                      content_type="application/json", HTTP_X_N8N_API_KEY=self.key_a)
        self.assertFalse(Client().get(reverse("api_automation_sync_health"), HTTP_X_N8N_API_KEY=self.key_a).json()["needs_alert"])
        hb = Client().get(reverse("api_automation_sync_health"), HTTP_X_N8N_API_KEY=self.key_b).json()
        self.assertTrue(hb["needs_alert"])                                       # B is still alerted

    def test_revoked_unknown_and_suspended_organisations_are_refused_everywhere(self):
        self.assertEqual(self.lead("gwx_" + "x" * 40).status_code, 401)
        revoke_keys(self.a)
        self.assertEqual(self.lead(self.key_a).status_code, 401)
        self.b.status = "suspended"
        self.b.save()
        self.assertEqual(self.lead(self.key_b, phone="9888888888").status_code, 401)
        self.assertEqual(Client().get(reverse("api_automation_sync_health"), HTTP_X_N8N_API_KEY=self.key_b).status_code, 401)

    def test_only_hashes_are_stored(self):
        with platform_scope():
            for row in OrganizationApiKey.objects.all():
                self.assertEqual(len(row.key_hash), 64)
                self.assertNotIn(self.key_a, row.key_hash)
                self.assertNotIn(self.key_a, row.prefix)
            self.assertNotIn(self.key_a, " ".join(OrganizationApiKey.objects.values_list("key_hash", flat=True)))


class LegacyKeyCompatibilityTests(KeyBase):
    def test_legacy_key_still_creates_growwex_leads_with_km_ids(self):
        r = self.lead(LEGACY, phone="9555555555")
        self.assertEqual(r.status_code, 201, r.content)
        lead = self.org_of("9555555555")
        self.assertEqual(lead.organization_id, self.gw.pk)
        self.assertEqual(lead.display_id, f"KM-{lead.pk}")                        # existing KM-<pk> ids are unchanged

    def test_legacy_key_can_never_reach_another_organisation(self):
        self.lead(LEGACY, phone="9444444444", organization=self.a.pk)
        self.assertEqual(self.org_of("9444444444").organization_id, self.gw.pk)

    def test_legacy_use_is_recorded_without_storing_the_key(self):
        self.assertFalse(PlatformSetting.objects.filter(key="legacy_n8n_key_last_used").exists())
        self.lead(LEGACY, phone="9333333333")
        row = PlatformSetting.objects.get(key="legacy_n8n_key_last_used")
        self.assertRegex(row.value, r"^\d{4}-\d\d-\d\dT")
        self.assertNotIn(LEGACY, " ".join(PlatformSetting.objects.values_list("value", flat=True)))

    def test_organisation_keys_do_not_trigger_the_legacy_marker(self):
        self.lead(self.key_a, phone="9222222222")
        self.assertFalse(PlatformSetting.objects.filter(key="legacy_n8n_key_last_used").exists())

    def test_default_is_accepted_and_switch_off_refuses_only_the_legacy_key(self):
        self.assertEqual(self.lead(LEGACY, phone="9111111110").status_code, 201)
        with override_settings(N8N_LEGACY_KEY_ENABLED="0"):
            self.assertEqual(self.lead(LEGACY, phone="9111111111").status_code, 401)
            self.assertEqual(self.lead(self.key_a, phone="9111111112").status_code, 201)       # organisation keys unaffected
        self.assertEqual(self.lead(LEGACY, phone="9111111113").status_code, 201)                 # switching back restores it

    def test_legacy_key_is_refused_for_an_unusable_growwex_organisation(self):
        self.gw.status = "suspended"
        self.gw.save()
        self.assertEqual(self.lead(LEGACY, phone="9000000009").status_code, 401)

    def test_wrong_legacy_value_and_empty_setting_fail_closed(self):
        self.assertEqual(self.lead(LEGACY + "x").status_code, 401)
        with override_settings(N8N_API_KEY=""):
            self.assertEqual(self.lead("").status_code, 401)
            self.assertEqual(self.lead(LEGACY).status_code, 401)


class MigrationCommandTests(KeyBase):
    def run_cmd(self, *args, env=None):
        out = StringIO()
        call_command("n8n_key_migration", *args, stdout=out)
        return out.getvalue()

    def test_issue_creates_a_growwex_key_and_revokes_nothing(self):
        before = OrganizationApiKey.objects.filter(revoked_at__isnull=True).count()
        text = self.run_cmd("issue", "--org", "growwex")
        raw = [l for l in text.splitlines() if l.startswith("gwx_")][0]
        self.assertEqual(OrganizationApiKey.objects.filter(revoked_at__isnull=True).count(), before + 1)
        self.assertEqual(self.lead(raw, phone="9666666666").status_code, 201)
        self.assertEqual(self.org_of("9666666666").organization_id, self.gw.pk)
        self.assertEqual(self.lead(LEGACY, phone="9666666667").status_code, 201)                 # the legacy key still works
        self.assertEqual(self.lead(self.key_a, phone="9666666668").status_code, 201)
        self.assertTrue(PlatformAuditLog.objects.filter(action="org_api_key_issued", organization=self.gw).exists())

    def test_status_reports_without_printing_any_secret(self):
        self.lead(LEGACY, phone="9650000000")
        text = self.run_cmd("status")
        self.assertIn("Legacy N8N_API_KEY configured : yes", text)
        self.assertIn("alpha", text)
        self.assertNotIn(LEGACY, text)
        self.assertNotIn(self.key_a, text)
        self.assertNotRegex(text, r"last used\s+: never")

    def test_check_resolves_a_key_via_environment_variable(self):
        import os
        os.environ["GWX_TEST_KEY"] = self.key_b
        self.addCleanup(os.environ.pop, "GWX_TEST_KEY", None)
        self.assertIn("beta", self.run_cmd("check", "--key-env", "GWX_TEST_KEY"))
        os.environ["GWX_TEST_KEY"] = "gwx_nope"
        self.assertIn("NOTHING", self.run_cmd("check", "--key-env", "GWX_TEST_KEY"))

    def test_unknown_org_is_an_error(self):
        with self.assertRaises(Exception):
            self.run_cmd("issue", "--org", "does-not-exist")
