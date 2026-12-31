"""Cross-tenant isolation tests (two real organisations, real HTTP requests, enforce mode).

Every test here runs with TENANCY_MODE=enforce regardless of the environment, and WITHOUT the default Growwex context the legacy
suites use (``tenancy_no_default_org``): the organisation of a request can only come from the signed-in user's membership.
"""
import json
from datetime import date

from django.contrib.auth import get_user_model
from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from crm import rbac
from crm.models import (Activity, Holiday, Attendance, AuditLog, BackgroundJob, CallDevice, Contact, ImportBatch, Lead, PrivilegedNumber, Role,
                        Segment, Setting, StaffProfile, WebhookConfig)
from tenancy.access import org_users
from tenancy.context import TenantContextMissing, TenantViolation, organization_context, platform_scope
from tenancy.models import Organization, OrganizationMembership, PlatformOwner

User = get_user_model()


def make_org(name, slug, prefix):
    org = Organization.objects.create(name=name, slug=slug, lead_prefix=prefix)
    rbac.ensure_default_roles(org)
    return org


def make_admin(org, username):
    with organization_context(org):
        u = User.objects.create_user(username, password="pw", email=f"{username}@{org.slug}.test", first_name=username.title())
        p, _ = StaffProfile.objects.get_or_create(user=u)
        p.role, p.status = StaffProfile.ROLE_ADMIN, StaffProfile.STATUS_ACTIVE
        p.save()
        OrganizationMembership.objects.filter(user=u).update(org_role="admin")
    return u


@override_settings(TENANCY_MODE="enforce", ATTENDANCE_ENFORCED=False)
class TwoOrgBase(TestCase):
    tenancy_no_default_org = True

    @classmethod
    def setUpTestData(cls):
        cls.a = make_org("Org A", "org-a", "AA")
        cls.b = make_org("Org B", "org-b", "BB")
        cls.admin_a = make_admin(cls.a, "alice")
        cls.admin_b = make_admin(cls.b, "bob")
        with organization_context(cls.a):
            cls.lead_a = Lead.objects.create(customer_name="A Customer", contact_number="9111111111", work_profile="x", income="1",
                                             requirement="r", loan_amount=1, bank_calling="x", assigned_to=cls.admin_a)
            cls.contact_a = Contact.objects.create(name="A Contact", phone="9222222222", phone_normalized="9222222222")
            cls.segment_a = Segment.objects.create(name="A Segment", created_by=cls.admin_a)
            cls.setting_a = Setting.objects.create(key="company_name", value="Org A Pvt")
        with organization_context(cls.b):
            cls.lead_b = Lead.objects.create(customer_name="B Customer", contact_number="9333333333", work_profile="x", income="1",
                                             requirement="r", loan_amount=1, bank_calling="x", assigned_to=cls.admin_b)
            cls.contact_b = Contact.objects.create(name="B Contact", phone="9444444444", phone_normalized="9444444444")

    def client_for(self, user):
        c = Client()
        c.force_login(user)
        return c


class ManagerScopingTests(TwoOrgBase):
    def test_queries_are_scoped_by_context(self):
        with organization_context(self.a):
            self.assertEqual(list(Lead.objects.values_list("pk", flat=True)), [self.lead_a.pk])
            self.assertEqual(Contact.objects.count(), 1)
        with organization_context(self.b):
            self.assertEqual(list(Lead.objects.values_list("pk", flat=True)), [self.lead_b.pk])

    def test_get_by_other_orgs_pk_raises_does_not_exist(self):
        with organization_context(self.b):
            with self.assertRaises(Lead.DoesNotExist):
                Lead.objects.get(pk=self.lead_a.pk)

    def test_no_context_fails_closed(self):
        with self.assertRaises(TenantContextMissing):
            list(Lead.objects.all())
        with self.assertRaises(TenantContextMissing):
            Lead.objects.count()
        with self.assertRaises(TenantContextMissing):
            Lead.objects.filter(pk=self.lead_a.pk).update(status="x")

    def test_platform_scope_is_the_only_unscoped_path(self):
        with platform_scope():
            self.assertEqual(Lead.objects.count(), 2)
        self.assertEqual(Lead.all_orgs.count(), 2)   # explicit, greppable, allow-listed

    def test_writes_cannot_cross_organisations(self):
        with organization_context(self.b):
            with self.assertRaises(TenantViolation):
                self.lead_a.customer_name = "hijack"
                self.lead_a.save()
            with self.assertRaises(TenantViolation):
                Lead.objects.filter(pk=self.lead_b.pk).update(organization=self.a)

    def test_new_rows_take_the_organisation_from_context(self):
        with organization_context(self.b):
            c = Contact.objects.create(name="New", phone="9555555555", phone_normalized="9555555555")
        self.assertEqual(c.organization_id, self.b.pk)

    def test_bulk_create_is_stamped_and_guarded(self):
        with organization_context(self.b):
            Contact.objects.bulk_create([Contact(name="Bulk", phone="9666666666", phone_normalized="9666666666")])
            self.assertEqual(Contact.objects.get(name="Bulk").organization_id, self.b.pk)
            with self.assertRaises(TenantViolation):
                Contact.objects.bulk_create([Contact(name="X", organization=self.a)])

    def test_org_users_only_returns_members(self):
        with organization_context(self.a):
            self.assertEqual(set(org_users().values_list("username", flat=True)), {"alice"})
        with organization_context(self.b):
            self.assertEqual(set(org_users().values_list("username", flat=True)), {"bob"})

    def test_lead_id_prefix_comes_from_the_leads_organisation(self):
        self.assertEqual(self.lead_a.display_id, f"AA-{self.lead_a.pk}")
        self.assertEqual(self.lead_b.display_id, f"BB-{self.lead_b.pk}")

    def test_unique_per_org_role_keys_exist_in_both_orgs(self):
        with organization_context(self.a):
            ka = set(Role.objects.values_list("key", flat=True))
        with organization_context(self.b):
            kb = set(Role.objects.values_list("key", flat=True))
        self.assertTrue(ka and ka == kb)
        with platform_scope():
            self.assertEqual(Role.objects.filter(key="admin", organization__in=[self.a, self.b]).count(), 2)


class CrossTenantHttpTests(TwoOrgBase):
    """Org B's administrator (full admin inside B) tries every id-bearing route with ORG A's object ids."""

    def assertHidden(self, resp, what):
        allowed = (403, 404, 405) if what.startswith("GET") else (403, 404)      # 405 = POST-only route, nothing is read
        self.assertIn(resp.status_code, allowed, f"{what}: expected {allowed}, got {resp.status_code}")

    def test_lead_routes(self):
        c = self.client_for(self.admin_b)
        for name in ("lead_detail", "lead_edit", "lead_delete", "lead_action"):
            for method in ("get", "post"):
                r = getattr(c, method)(reverse(name, args=[self.lead_a.pk]))
                if name == "lead_action" and method == "get":      # the action endpoint just redirects a GET (no data is read)
                    self.assertNotEqual(r.status_code, 200)
                    continue
                self.assertHidden(r, f"{method.upper()} {name}")
        # the redirect target of that GET must itself be hidden
        self.assertHidden(c.get(reverse("lead_detail", args=[self.lead_a.pk])), "redirect target")
        r = c.get(reverse("lead_lazy_panel", args=[self.lead_a.pk, "activity"]))
        self.assertHidden(r, "lead_lazy_panel")
        self.assertTrue(Lead.all_orgs.filter(pk=self.lead_a.pk).exists())
        self.assertEqual(Lead.all_orgs.get(pk=self.lead_a.pk).customer_name, "A Customer")

    def test_contact_routes(self):
        c = self.client_for(self.admin_b)
        for name in ("contact_detail", "contact_edit", "contact_delete", "contact_action", "segment_add_contact"):
            for method in ("get", "post"):
                if name == "contact_action" and method == "get":
                    self.assertNotEqual(getattr(c, method)(reverse(name, args=[self.contact_a.pk])).status_code, 200)
                    continue
                self.assertHidden(getattr(c, method)(reverse(name, args=[self.contact_a.pk])), f"{method.upper()} {name}")
        self.assertFalse(Contact.all_orgs.get(pk=self.contact_a.pk).is_deleted)

    def test_segment_routes(self):
        c = self.client_for(self.admin_b)
        for name in ("segment_detail", "segment_edit", "segment_delete"):
            for method in ("get", "post"):
                self.assertHidden(getattr(c, method)(reverse(name, args=[self.segment_a.pk])), f"{method.upper()} {name}")
        self.assertTrue(Segment.all_orgs.filter(pk=self.segment_a.pk).exists())

    def test_staff_routes_cannot_touch_another_organisations_user(self):
        c = self.client_for(self.admin_b)
        for name in ("staff_detail", "staff_edit", "staff_remove", "staff_delete", "staff_toggle_status", "staff_credentials"):
            for method in ("get", "post"):
                self.assertHidden(getattr(c, method)(reverse(name, args=[self.admin_a.pk])), f"{method.upper()} {name}")
        a = User.objects.get(pk=self.admin_a.pk)
        self.assertTrue(a.is_active)
        self.assertEqual(a.staff_profile.status, StaffProfile.STATUS_ACTIVE)

    def test_staff_list_shows_only_own_organisation(self):
        r = self.client_for(self.admin_b).get(reverse("staff_list"))
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn("bob", body.lower())
        self.assertNotIn("alice", body.lower())

    def test_lead_and_contact_lists_never_show_other_org_rows(self):
        c = self.client_for(self.admin_b)
        for name in ("all_leads", "contacts", "dashboard"):
            r = c.get(reverse(name))
            self.assertEqual(r.status_code, 200, name)
            body = r.content.decode()
            self.assertNotIn("A Customer", body, name)
            self.assertNotIn("A Contact", body, name)
            self.assertNotIn("9111111111", body, name)

    def test_search_cannot_find_other_org_rows(self):
        c = self.client_for(self.admin_b)
        link = f"/leads/{self.lead_a.pk}/"          # the search box echoes the query, so look for the row's link instead
        for q in ("A Customer", "9111111111", f"AA-{self.lead_a.pk}", str(self.lead_a.pk)):
            r = c.get(reverse("all_leads"), {"q": q})
            self.assertEqual(r.status_code, 200)
            self.assertNotIn(link, r.content.decode(), q)

    def test_exports_contain_only_own_organisation(self):
        c = self.client_for(self.admin_b)
        for name in ("leads_export", "contacts_export"):
            r = c.get(reverse(name))
            if r.status_code != 200:
                continue
            body = b"".join(r.streaming_content) if getattr(r, "streaming", False) else r.content
            text = body.decode(errors="ignore")
            self.assertNotIn("A Customer", text, name)
            self.assertNotIn("A Contact", text, name)
            self.assertNotIn("9111111111", text, name)

    def test_settings_are_per_organisation(self):
        with organization_context(self.b):
            self.assertFalse(Setting.objects.filter(key="company_name").exists())
        r = self.client_for(self.admin_b).get(reverse("settings_page"))
        self.assertNotIn("Org A Pvt", r.content.decode())

    def test_jobs_and_imports_are_scoped(self):
        with organization_context(self.a):
            job = BackgroundJob.objects.create(kind="export", title="A export", total=1, params={}, created_by=self.admin_a)
            batch = ImportBatch.objects.create(code="IMP-ISO-A", file_name="a.csv", uploaded_by=self.admin_a)
        c = self.client_for(self.admin_b)
        for name, pk in (("job_detail", job.pk), ("deferred_export_download", job.pk), ("import_detail", batch.pk),
                         ("import_map", batch.pk), ("import_errors", batch.pk), ("import_undo", batch.pk)):
            for method in ("get", "post"):
                self.assertHidden(getattr(c, method)(reverse(name, args=[pk])), f"{method.upper()} {name}")


class PlatformAccessTests(TwoOrgBase):
    def test_org_admin_cannot_reach_platform_console_or_django_admin(self):
        c = self.client_for(self.admin_a)
        self.assertEqual(c.get("/platform/").status_code, 403)
        self.assertNotEqual(c.get("/admin/").status_code, 200)
        self.assertNotEqual(c.get("/admin/crm/lead/").status_code, 200)

    def test_staff_or_superuser_flags_alone_do_not_open_admin_or_console(self):
        with organization_context(self.a):
            u = User.objects.create_user("flagged", password="pw", is_staff=True, is_superuser=True)
        c = self.client_for(u)
        self.assertEqual(c.get("/platform/").status_code, 403)
        self.assertNotEqual(c.get("/admin/").status_code, 200)

    def test_platform_owner_reaches_console_and_admin(self):
        with organization_context(self.a):
            owner = User.objects.create_user("owner", password="pw", is_staff=True, is_superuser=True)
        PlatformOwner.objects.create(user=owner)
        c = self.client_for(owner)
        self.assertEqual(c.get("/platform/").status_code, 200)
        self.assertEqual(c.get("/admin/").status_code, 200)

    def test_last_platform_owner_cannot_be_removed_or_deactivated(self):
        from tenancy.signals import LastPlatformOwnerProtected
        with organization_context(self.a):
            owner = User.objects.create_user("owner2", password="pw")
        po = PlatformOwner.objects.create(user=owner)
        with self.assertRaises(LastPlatformOwnerProtected), transaction.atomic():
            po.delete()
        po.is_active = False
        with self.assertRaises(LastPlatformOwnerProtected), transaction.atomic():
            po.save()
        self.assertTrue(PlatformOwner.objects.filter(pk=po.pk, is_active=True).exists())

    def test_session_workspace_value_is_ignored_for_normal_users(self):
        c = self.client_for(self.admin_a)
        s = c.session
        s["tenancy.workspace_org_id"] = self.b.pk
        s.save()
        r = c.get(reverse("all_leads"))
        body = r.content.decode()
        self.assertIn("A Customer", body)
        self.assertNotIn("B Customer", body)

    def test_url_parameters_cannot_switch_organisation(self):
        c = self.client_for(self.admin_a)
        for params in ({"org": self.b.pk}, {"organization_id": self.b.pk}, {"organization": self.b.pk}):
            body = c.get(reverse("all_leads"), params).content.decode()
            self.assertNotIn("B Customer", body)
        r = c.get(reverse("all_leads"), HTTP_X_ORGANIZATION=str(self.b.pk))
        self.assertNotIn("B Customer", r.content.decode())

    def test_workspace_switch_is_owner_only_and_audited(self):
        from tenancy.models import PlatformAuditLog
        with organization_context(self.a):
            owner = User.objects.create_user("owner3", password="pw", is_staff=True, is_superuser=True)
        PlatformOwner.objects.create(user=owner)
        # an org admin posting to the switch endpoint gets 404 and nothing is recorded
        r = self.client_for(self.admin_a).post(reverse("platform:workspace_open", args=[self.b.pk]))
        self.assertEqual(r.status_code, 403)
        self.assertFalse(PlatformAuditLog.objects.filter(action="workspace_open").exists())
        # the owner can, it is audited, and the workspace really is org B's
        c = self.client_for(owner)
        self.assertEqual(c.post(reverse("platform:workspace_open", args=[self.b.pk])).status_code, 302)
        log = PlatformAuditLog.objects.get(action="workspace_open")
        self.assertEqual((log.actor_id, log.organization_id), (owner.pk, self.b.pk))
        body = c.get(reverse("all_leads")).content.decode()
        self.assertIn("B Customer", body)
        self.assertNotIn("A Customer", body)
        c.post(reverse("platform:workspace_exit"))
        self.assertTrue(PlatformAuditLog.objects.filter(action="workspace_close").exists())

    def test_suspended_organisation_is_locked_out(self):
        self.b.status = "suspended"
        self.b.save()
        r = self.client_for(self.admin_b).get(reverse("dashboard"))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.client_for(self.admin_a).get(reverse("dashboard")).status_code, 200)


class CacheKeyTests(TwoOrgBase):
    def test_cache_keys_include_the_organisation(self):
        from crm import cache_utils
        with organization_context(self.a):
            ka = cache_utils.make_key("filters", "same", "parts")
        with organization_context(self.b):
            kb = cache_utils.make_key("filters", "same", "parts")
        self.assertNotEqual(ka, kb)
        self.assertIn(f"o{self.a.pk}", ka)

    def test_bumping_one_organisations_namespace_leaves_the_other(self):
        from crm import cache_utils
        with organization_context(self.b):
            before = cache_utils.make_key("analytics", "x")
        with organization_context(self.a):
            cache_utils.bump("analytics")
        with organization_context(self.b):
            self.assertEqual(cache_utils.make_key("analytics", "x"), before)


class ApiKeyAndDeviceTests(TwoOrgBase):
    """A credential resolves to ONE organisation; nothing in the body/headers can pick another."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from tenancy.apikeys import issue_key
        cls.key_a, cls.key_b = issue_key(cls.a), issue_key(cls.b)

    def post_lead(self, key, **extra):
        body = {"customer_name": "API Lead", "contact_number": "9777777777", "work_profile": "Salaried", "income": "1",
                "requirement": "Home Loan", "loan_amount": 1, "bank_calling": "X"}
        body.update(extra)
        return Client().post(reverse("api_lead_create"), data=json.dumps(body), content_type="application/json",
                             HTTP_X_N8N_API_KEY=key)

    def test_each_key_creates_leads_only_in_its_own_organisation(self):
        r = self.post_lead(self.key_b)
        self.assertEqual(r.status_code, 201, r.content)
        with platform_scope():
            lead = Lead.objects.get(contact_number="9777777777")
        self.assertEqual(lead.organization_id, self.b.pk)
        self.assertTrue(lead.display_id.startswith("BB-"))

    def test_body_cannot_name_another_organisation(self):
        r = self.post_lead(self.key_b, organization=self.a.pk, organization_id=self.a.pk, org=self.a.pk)
        self.assertEqual(r.status_code, 201, r.content)
        with platform_scope():
            self.assertEqual(Lead.objects.get(contact_number="9777777777").organization_id, self.b.pk)

    def test_owner_lookup_cannot_assign_to_another_organisations_user(self):
        r = self.post_lead(self.key_b, crm_owner="alice")        # alice belongs to org A
        with platform_scope():
            lead = Lead.objects.filter(contact_number="9777777777").first()
        self.assertTrue(lead is None or lead.assigned_to_id != self.admin_a.pk)

    def test_unknown_revoked_and_suspended_keys_are_refused(self):
        from tenancy.apikeys import revoke_keys
        self.assertEqual(self.post_lead("gwx_unknown").status_code, 401)
        revoke_keys(self.a)
        self.assertEqual(self.post_lead(self.key_a).status_code, 401)
        self.b.status = "suspended"
        self.b.save()
        self.assertEqual(self.post_lead(self.key_b).status_code, 401)

    def test_automation_endpoints_only_see_their_own_organisation(self):
        from django.utils import timezone
        with organization_context(self.a):
            Lead.objects.filter(pk=self.lead_a.pk).update(next_followup_date=timezone.localdate(), followup_status="pending")
        r = Client().get(reverse("api_automation_sync_health"), HTTP_X_N8N_API_KEY=self.key_b)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["failed"], 0)
        r = Client().get(reverse("api_automation_followups_due"), HTTP_X_N8N_API_KEY=self.key_b)
        self.assertNotIn("A Customer", json.dumps(r.json()))

    def test_device_token_resolves_to_the_devices_organisation(self):
        from crm.models import hash_token
        with organization_context(self.a):
            dev = CallDevice.objects.create(staff=self.admin_a, label="A phone", token_hash=hash_token("tok-a"), is_active=True)
        r = Client().post(reverse("api_calling_sync"), data="{}", content_type="application/json", HTTP_AUTHORIZATION="Bearer tok-a")
        self.assertNotEqual(r.status_code, 401)
        r = Client().post(reverse("api_calling_sync"), data="{}", content_type="application/json", HTTP_AUTHORIZATION="Bearer nope")
        self.assertEqual(r.status_code, 401)

    def test_pairing_code_shared_by_two_organisations_is_refused(self):
        from django.utils import timezone
        exp = timezone.now() + timezone.timedelta(minutes=5)
        for org, staff in ((self.a, self.admin_a), (self.b, self.admin_b)):
            with organization_context(org):
                CallDevice.objects.create(staff=staff, label="p", pairing_code="123456", pairing_code_expires=exp)
        r = Client().post(reverse("api_calling_pair"), data=json.dumps({"pairing_code": "123456", "device_id": "d1"}),
                          content_type="application/json")
        self.assertEqual(r.status_code, 404)


class UploadIsolationTests(TwoOrgBase):
    def test_upload_dirs_are_per_organisation_and_paths_are_verified(self):
        import tempfile
        from pathlib import Path
        from crm import importer
        with tempfile.TemporaryDirectory() as root, override_settings(IMPORT_UPLOAD_DIR=root):
            with organization_context(self.a):
                da = importer.upload_dir()
            with organization_context(self.b):
                db = importer.upload_dir()
            self.assertNotEqual(da, db)
            self.assertEqual(da.name, f"org_{self.a.pk}")
            fa = da / "IMP-A.csv"
            fa.write_text("name,phone\nA,9111111111\n")
            with organization_context(self.a):
                batch_a = ImportBatch.objects.create(code="IMP-A", file_name="a.csv", stored_path=str(fa), file_type="csv")
                self.assertEqual(importer.stored_file(batch_a), str(fa.resolve()))
            # a batch row of org B that points at org A's file is refused
            with organization_context(self.b):
                forged = ImportBatch.objects.create(code="IMP-FORGED", file_name="x.csv", stored_path=str(fa), file_type="csv")
                with self.assertRaises(importer.ImportProblem):
                    importer.stored_file(forged)
                outside = ImportBatch.objects.create(code="IMP-OUT", file_name="x.csv", stored_path="/etc/passwd", file_type="csv")
                with self.assertRaises(importer.ImportProblem):
                    importer.stored_file(outside)


class WebhookAndJobIsolationTests(TwoOrgBase):
    PHONE_A, PHONE_B = "1000000000001", "2000000000002"

    def setUp(self):
        import os
        from unittest import mock
        from engage.models import WhatsAppConfig, WhatsAppMessage  # noqa: F401
        from engage.whatsapp import crypto
        env = mock.patch.dict(os.environ, {"ENGAGE_ENCRYPTION_KEY": crypto.generate_key(), "WHATSAPP_APP_SECRET": "",
                                           "WHATSAPP_VERIFY_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        self.secrets = {self.a.pk: "secret-of-org-a", self.b.pk: "secret-of-org-b"}
        for org, phone in ((self.a, self.PHONE_A), (self.b, self.PHONE_B)):
            with organization_context(org):
                WhatsAppConfig.objects.create(
                    workspace_key="default", phone_number_id=phone, waba_id=f"waba-{org.pk}",
                    app_secret_enc=crypto.encrypt(self.secrets[org.pk]), verify_token_enc=crypto.encrypt(f"verify-{org.slug}"))
        seen = []
        self.seen = seen

        def fake_ingest(raw, meta, request=None):
            from tenancy.context import get_current_org_id
            seen.append(get_current_org_id())
            return {"status": "ok"}
        p = mock.patch("engage.whatsapp.gateway.ingest", side_effect=fake_ingest)
        p.start()
        self.addCleanup(p.stop)

    def post(self, phone, secret, extra_phone=None):
        import hashlib
        import hmac
        changes = [{"field": "messages", "value": {"metadata": {"phone_number_id": phone}}}]
        if extra_phone:
            changes.append({"field": "messages", "value": {"metadata": {"phone_number_id": extra_phone}}})
        raw = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "x", "changes": changes}]}).encode()
        sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return Client().post(reverse("engage:whatsapp_webhook"), data=raw, content_type="application/json", HTTP_X_HUB_SIGNATURE_256=sig)

    def test_event_is_processed_inside_the_organisation_that_owns_the_phone_number(self):
        self.assertEqual(self.post(self.PHONE_B, self.secrets[self.b.pk]).status_code, 200)
        self.assertEqual(self.seen, [self.b.pk])
        self.assertEqual(self.post(self.PHONE_A, self.secrets[self.a.pk]).status_code, 200)
        self.assertEqual(self.seen, [self.b.pk, self.a.pk])

    def test_a_valid_signature_of_another_organisation_does_not_authenticate(self):
        r = self.post(self.PHONE_B, self.secrets[self.a.pk])       # B's phone number, signed with A's secret
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.seen, [])

    def test_unknown_phone_number_is_discarded_and_audited(self):
        from tenancy.models import PlatformAuditLog
        r = self.post("999999999", self.secrets[self.a.pk])
        self.assertEqual((r.status_code, r.json()["status"]), (200, "ignored"))
        self.assertEqual(self.seen, [])
        self.assertTrue(PlatformAuditLog.objects.filter(action="webhook_unrouted").exists())

    def test_payload_mixing_two_organisations_is_refused(self):
        r = self.post(self.PHONE_A, self.secrets[self.a.pk], extra_phone=self.PHONE_B)
        self.assertEqual(r.json()["status"], "ignored")
        self.assertEqual(self.seen, [])

    def test_verification_handshake_identifies_the_organisation_by_its_own_token(self):
        ok = Client().get(reverse("engage:whatsapp_webhook"), {"hub.mode": "subscribe", "hub.verify_token": "verify-org-b",
                                                                  "hub.challenge": "42"})
        self.assertNotEqual(ok.status_code, 405)
        bad = Client().get(reverse("engage:whatsapp_webhook"), {"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "42"})
        self.assertEqual(bad.status_code, 403)

    def test_environment_secrets_belong_to_growwex_only(self):
        import os
        from unittest import mock
        from engage.models import WhatsAppConfig
        from engage.whatsapp import service
        gw = Organization.objects.get(slug="growwex")       # created by the backfill migration
        rbac.ensure_default_roles(gw)
        with organization_context(gw):
            cfg_gw = WhatsAppConfig.objects.create(workspace_key="default")
        with mock.patch.dict(os.environ, {"WHATSAPP_APP_SECRET": "env-secret"}):
            self.assertEqual(service.get_secret(cfg_gw, "app_secret"), "env-secret")
            with organization_context(self.a):
                cfg_a = WhatsAppConfig.objects.get()
            self.assertEqual(service.get_secret(cfg_a, "app_secret"), "secret-of-org-a")     # never the env value

    def test_background_job_runs_in_the_organisation_of_its_row(self):
        from unittest import mock
        from crm import jobs
        from tenancy.context import get_current_org_id
        with organization_context(self.b):
            job = BackgroundJob.objects.create(kind="export", title="B job", total=1, params={}, created_by=self.admin_b)
        seen = []
        with mock.patch("crm.jobs._execute_job", side_effect=lambda pk: seen.append(get_current_org_id())):
            jobs.execute_job(job.pk)          # called with NO context, like a worker thread / cron process
        self.assertEqual(seen, [self.b.pk])

    def test_job_without_an_organisation_is_refused_in_enforce_mode(self):
        from unittest import mock
        from crm import jobs
        with platform_scope():
            job = BackgroundJob.objects.create(kind="export", title="orphan", total=1, params={}, created_by=self.admin_a)
            BackgroundJob.all_orgs.filter(pk=job.pk).update(organization=None)
        with mock.patch("crm.jobs._execute_job") as run:
            jobs.execute_job(job.pk)
            run.assert_not_called()
        self.assertEqual(BackgroundJob.all_orgs.get(pk=job.pk).status, BackgroundJob.STATUS_FAILED)

    def test_deferred_export_download_is_only_for_the_owning_organisation(self):
        with organization_context(self.a):
            job = BackgroundJob.objects.create(kind="export", title="A", total=1, params={}, created_by=self.admin_a)
        r = self.client_for(self.admin_b).get(reverse("deferred_export_download", args=[job.pk]))
        self.assertEqual(r.status_code, 404)

    def test_management_command_runs_once_per_organisation_with_context(self):
        from io import StringIO
        from unittest import mock
        from django.core.management import call_command
        from tenancy.context import get_current_org_id
        seen = []
        # exercise the decorator directly with a throw-away command class
        from django.core.management.base import BaseCommand
        from tenancy.commands import per_organization

        @per_organization
        class Demo(BaseCommand):
            def add_arguments(self, parser):
                pass

            def handle(self, *a, **o):
                seen.append(get_current_org_id())
        out = StringIO()
        call_command(Demo(), stdout=out, stderr=out)
        self.assertTrue({self.a.pk, self.b.pk} <= set(seen))          # every ACTIVE organisation (Growwex too)
        seen.clear()
        call_command(Demo(), "--org=org-b", stdout=out, stderr=out)
        self.assertEqual(seen, [self.b.pk])


class FullIdRouteSweepTests(TwoOrgBase):
    """Every remaining id-bearing route (beyond leads/contacts/segments/staff/jobs/imports covered above): org B's admin uses ORG A's ids."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from crm.models import (AttendanceEvent, Holiday, RequirementCategory, RequirementField, TrustedDevice)
        from django.utils import timezone
        with organization_context(cls.a):
            cls.holiday = Holiday.objects.create(name="A Day", start_date=date(2026, 12, 25), end_date=date(2026, 12, 25))
            cls.cat = RequirementCategory.objects.create(key="a_cat", name="A cat", sheet_tab="A")
            cls.field = RequirementField.objects.create(category=cls.cat, key="a_field", label="A field")
            cls.role = Role.objects.create(key="a_custom", name="A Custom Role")
            cls.number = PrivilegedNumber.objects.create(phone_number="9000011111")
            cls.cdevice = CallDevice.objects.create(staff=cls.admin_a, label="A", is_active=True)
            cls.tdevice = TrustedDevice.objects.create(user=cls.admin_a)
            cls.attendance = Attendance.objects.create(user=cls.admin_a, work_date=date(2026, 12, 1), start_time=timezone.now())
            cls.event = AttendanceEvent.objects.create(action="check_in", event_type="check_in", outcome="allowed", user=cls.admin_a)
            cls.hook = WebhookConfig.objects.create(key="only-in-a", name="A hook")

    def hidden(self, name, *args, post_only=False, redirect_ok=False):
        """403/404/405 everywhere. ``redirect_ok``: the view answers an unknown id with a redirect + message; the caller then asserts
        the object was NOT touched."""
        c = self.client_for(self.admin_b)
        for method in (("post",) if post_only else ("get", "post")):
            r = getattr(c, method)(reverse(name, args=list(args)), data={})
            allowed = (403, 404, 405) + ((302,) if redirect_ok else ())
            self.assertIn(r.status_code, allowed, f"{method.upper()} {name}{args}: got {r.status_code}")

    def test_holidays(self):
        for n in ("holiday_edit", "holiday_toggle", "holiday_delete"):
            self.hidden(n, self.holiday.pk)
        self.assertTrue(Holiday.all_orgs.filter(pk=self.holiday.pk, is_active=True).exists())

    def test_requirements(self):
        self.hidden("requirement_category_edit", self.cat.pk)
        self.hidden("requirement_field_edit", self.field.pk)
        self.hidden("requirement_field_delete", self.field.pk)
        for kind in ("category", "field"):
            self.hidden("requirement_toggle", kind, self.cat.pk)

    def test_roles(self):
        for n in ("role_edit", "role_toggle", "role_delete"):
            self.hidden(n, self.role.pk)
        self.assertTrue(Role.all_orgs.filter(pk=self.role.pk).exists())

    def test_calling(self):
        self.hidden("calling_device_toggle", self.cdevice.pk, redirect_ok=True)
        self.hidden("calling_device_delete", self.cdevice.pk, redirect_ok=True)
        self.hidden("calling_privileged_number_toggle", self.number.pk, redirect_ok=True)
        self.assertTrue(CallDevice.all_orgs.get(pk=self.cdevice.pk).is_active)         # untouched
        self.assertTrue(PrivilegedNumber.all_orgs.get(pk=self.number.pk).is_active)

    def test_attendance(self):
        self.hidden("attendance_device_revoke", self.tdevice.pk)
        self.hidden("attendance_event_review", self.event.pk)
        self.hidden("staff_attendance_detail", self.attendance.pk)
        self.hidden("staff_attendance_correct", self.attendance.pk)

    def test_webhook_configs_by_key(self):
        for n in ("webhook_save", "webhook_test", "webhook_delete"):
            self.hidden(n, "only-in-a")
        self.assertTrue(WebhookConfig.all_orgs.filter(key="only-in-a").exists())

    def test_lazy_panels_and_followups(self):
        self.hidden("contact_lazy_panel", self.contact_a.pk, "activity")
        self.hidden("segment_remove_contact", self.segment_a.pk, self.contact_a.pk)
        self.hidden("followup_complete", "lead", self.lead_a.pk)

    def test_bulk_actions_ignore_other_organisations_ids(self):
        c = self.client_for(self.admin_b)
        c.post(reverse("bulk_action", args=["leads"]), {"action": "delete", "ids": [self.lead_a.pk], "selected": [self.lead_a.pk]})
        c.post(reverse("bulk_action", args=["contacts"]), {"action": "delete", "ids": [self.contact_a.pk], "selected": [self.contact_a.pk]})
        self.assertEqual(Lead.all_orgs.get(pk=self.lead_a.pk).customer_name, "A Customer")
        self.assertFalse(Contact.all_orgs.get(pk=self.contact_a.pk).is_deleted)

    def test_django_admin_is_closed_to_org_admins_even_for_their_own_data(self):
        c = self.client_for(self.admin_b)
        for path in ("/admin/", "/admin/crm/lead/", f"/admin/crm/lead/{self.lead_a.pk}/change/", "/admin/auth/user/",
                     f"/admin/auth/user/{self.admin_a.pk}/change/"):
            self.assertNotEqual(c.get(path).status_code, 200, path)
        r = c.post(f"/admin/crm/lead/{self.lead_a.pk}/delete/", {"post": "yes"})
        self.assertNotEqual(r.status_code, 200)
        self.assertTrue(Lead.all_orgs.filter(pk=self.lead_a.pk).exists())

    def test_every_dashboard_page_for_org_b_is_free_of_org_a_data(self):
        c = self.client_for(self.admin_b)
        for name in ("dashboard", "all_leads", "contacts", "staff_list", "roles", "segments", "holidays", "calling_dashboard", "reports"):
            try:
                url = reverse(name)
            except Exception:
                continue
            r = c.get(url)
            if r.status_code == 200:
                text = r.content.decode(errors="ignore")
                for needle in ("A Customer", "A Contact", "alice", "A Segment", "A Custom Role", "A Day"):
                    self.assertNotIn(needle, text, f"{name} leaked {needle}")


class ThreadContextTests(TwoOrgBase):
    def test_start_thread_carries_the_callers_organisation(self):
        from tenancy.context import get_current_org_id, start_thread
        seen = []
        with organization_context(self.b):
            t = start_thread(lambda: seen.append(get_current_org_id()))
        t.join(5)
        self.assertEqual(seen, [self.b.pk])

    def test_plain_thread_has_no_context_and_fails_closed(self):
        import threading
        errs = []

        def work():
            try:
                list(Lead.objects.all())
            except TenantContextMissing as e:
                errs.append(e)
        with organization_context(self.a):
            t = threading.Thread(target=work)
            t.start()
            t.join(5)
        self.assertEqual(len(errs), 1)

    def test_lead_sync_drain_runs_once_per_active_organisation(self):
        from unittest import mock
        from crm import lead_sync
        from tenancy.context import get_current_org_id
        seen = []
        self.b.status = "suspended"
        self.b.save()
        with mock.patch.object(lead_sync, "drain_due_events", side_effect=lambda *a, **k: seen.append(get_current_org_id())):
            lead_sync._drain_all_organisations()
        self.assertIn(self.a.pk, seen)
        self.assertNotIn(self.b.pk, seen)                 # suspended organisations are not drained


class LegacyWhatsAppRoutingTests(TwoOrgBase):
    """The compatibility fallback is narrow, reversible and ends when a second organisation configures WhatsApp."""

    def setUp(self):
        import os
        from unittest import mock
        from engage.models import WhatsAppConfig
        from engage.whatsapp import crypto
        env = mock.patch.dict(os.environ, {"ENGAGE_ENCRYPTION_KEY": crypto.generate_key(), "WHATSAPP_APP_SECRET": "", "WHATSAPP_VERIFY_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        self.crypto, self.Config = crypto, WhatsAppConfig
        self.seen = []
        p = mock.patch("engage.whatsapp.gateway.ingest", side_effect=lambda raw, meta, request=None: self.seen.append(__import__("tenancy.context", fromlist=["x"]).get_current_org_id()) or {"status": "ok"})
        p.start()
        self.addCleanup(p.stop)

    def config(self, org, phone):
        with organization_context(org):
            self.Config.objects.create(workspace_key="default", phone_number_id=phone, waba_id=f"w{org.pk}",
                                       app_secret_enc=self.crypto.encrypt(f"sec-{org.pk}"), verify_token_enc=self.crypto.encrypt("v"))

    def post(self, org, ids=(), entry_id="zzz"):
        import hashlib
        import hmac
        changes = [{"field": "messages", "value": {"metadata": {"phone_number_id": i}}} for i in ids] or [{"field": "message_template_status_update", "value": {}}]
        raw = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": entry_id, "changes": changes}]}).encode()
        sig = "sha256=" + hmac.new(f"sec-{org.pk}".encode(), raw, hashlib.sha256).hexdigest()
        return Client().post(reverse("engage:whatsapp_webhook"), data=raw, content_type="application/json", HTTP_X_HUB_SIGNATURE_256=sig)

    def test_event_without_phone_ids_goes_to_the_only_configured_organisation(self):
        self.config(self.a, "111")
        self.assertEqual(self.post(self.a).json()["status"], "ok")
        self.assertEqual(self.seen, [self.a.pk])

    def test_event_for_a_different_phone_number_is_not_routed_to_the_only_configured_organisation(self):
        self.config(self.a, "111")
        self.assertEqual(self.post(self.a, ids=["999"]).json()["status"], "ignored")
        self.assertEqual(self.seen, [])

    def test_fallback_ends_when_a_second_organisation_configures_whatsapp(self):
        self.config(self.a, "111")
        self.config(self.b, "222")
        self.assertEqual(self.post(self.a).json()["status"], "ignored")
        self.assertEqual(self.seen, [])
        self.assertEqual(self.post(self.b, ids=["222"]).json()["status"], "ok")
        self.assertEqual(self.seen, [self.b.pk])

    def test_fallback_can_be_switched_off(self):
        self.config(self.a, "111")
        with override_settings(ENGAGE_LEGACY_SINGLE_ORG_ROUTING=False):
            self.assertEqual(self.post(self.a).json()["status"], "ignored")
        self.assertEqual(self.seen, [])

    def test_duplicate_delivery_is_processed_once_per_organisation(self):
        from engage.models import WhatsAppRawEvent
        self.config(self.a, "111")
        self.config(self.b, "222")
        for _ in range(2):
            self.post(self.b, ids=["222"])
        self.assertEqual(len(self.seen), 2)               # the gateway is called; de-duplication is the gateway's job (unique per organisation)
        with platform_scope():
            self.assertEqual(WhatsAppRawEvent.objects.filter(organization=self.a).count(), 0)


class ExplicitContextBeatsPlatformScopeTests(TwoOrgBase):
    def test_organization_context_inside_platform_scope_is_still_scoped(self):
        with platform_scope():
            self.assertEqual(Lead.objects.count(), 2)                # platform scope: everything
            with organization_context(self.b):
                self.assertEqual(list(Lead.objects.values_list("pk", flat=True)), [self.lead_b.pk])
                self.assertEqual(Role.objects.filter(key="admin").count(), 1)
            self.assertEqual(Lead.objects.count(), 2)                # back to platform scope afterwards

    def test_new_staff_of_a_new_organisation_gets_that_organisations_role(self):
        with platform_scope():
            with organization_context(self.b):
                u = User.objects.create_user("fresh_b", password="pw")
        profile = StaffProfile.all_orgs.get(user=u)
        self.assertEqual(profile.organization_id, self.b.pk)
        self.assertEqual(profile.crm_role.organization_id, self.b.pk)

    def test_saving_a_row_that_points_at_another_organisations_row_is_refused(self):
        with organization_context(self.a):
            seg = Segment.objects.get(pk=self.segment_a.pk)
        with organization_context(self.b):
            contact_b = Contact.objects.get(pk=self.contact_b.pk)
            from crm.models import ContactSegment
            with self.assertRaises(TenantViolation):
                ContactSegment(contact=contact_b, segment=seg).save()
