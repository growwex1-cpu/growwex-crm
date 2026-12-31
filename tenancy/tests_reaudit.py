"""Independent re-audit probes (Phase 2 final verification): foreign-key injection through POST bodies and privilege escalation attempts."""
from django.test import override_settings
from django.urls import reverse

from crm import services
from crm.models import AssignmentHistory, Contact, Lead, StaffProfile
from tenancy.context import organization_context, platform_scope
from tenancy.models import OrganizationMembership, PlatformOwner

from .tests_isolation import TwoOrgBase, User, make_admin


class ForeignKeyInjectionTests(TwoOrgBase):
    """Org B's administrator posts ORG A's ids where an id of their own organisation is expected."""

    def setUp(self):
        self.c = self.client_for(self.admin_b)

    def test_transfer_lead_to_another_organisations_user(self):
        r = self.c.post(reverse("lead_action", args=[self.lead_b.pk]),
                        {"action": "transfer", "to_user": self.admin_a.pk, "reason": "x"})
        self.assertNotEqual(Lead.all_orgs.get(pk=self.lead_b.pk).assigned_to_id, self.admin_a.pk)

    def test_assign_contact_to_another_organisations_user(self):
        self.c.post(reverse("contact_action", args=[self.contact_b.pk]), {"action": "assign", "to_user": self.admin_a.pk, "reason": "x"})
        self.assertNotEqual(Contact.all_orgs.get(pk=self.contact_b.pk).current_assigned_to_id, self.admin_a.pk)

    def test_bulk_assign_to_another_organisations_user(self):
        self.c.post(reverse("bulk_action", args=["contacts"]), {"action": "assign", "ids": [self.contact_b.pk], "selected": [self.contact_b.pk],
                                                              "method": "one", "staff_ids": [self.admin_a.pk], "to_user": self.admin_a.pk})
        self.assertNotEqual(Contact.all_orgs.get(pk=self.contact_b.pk).current_assigned_to_id, self.admin_a.pk)
        with platform_scope():
            self.assertFalse(AssignmentHistory.objects.filter(to_user=self.admin_a, organization=self.b).exists())

    def test_service_layer_refuses_cross_organisation_targets(self):
        with organization_context(self.b):
            lead = Lead.objects.get(pk=self.lead_b.pk)
            with self.assertRaises(services.AssignmentError):
                services.assign_lead(lead, self.admin_a, self.admin_b)

    def test_segment_membership_cannot_mix_organisations(self):
        r = self.c.post(reverse("segment_add_contact", args=[self.contact_b.pk]), {"segment": self.segment_a.pk, "segment_id": self.segment_a.pk})
        from crm.models import ContactSegment
        with platform_scope():
            self.assertFalse(ContactSegment.objects.filter(segment=self.segment_a, contact=self.contact_b).exists())


class PrivilegeEscalationTests(TwoOrgBase):
    def test_org_admin_cannot_make_anyone_super_admin_or_platform_owner_via_staff_forms(self):
        c = self.client_for(self.admin_b)
        for extra in ({"is_superuser": "on"}, {"is_staff": "on"}, {"platform_owner": "on"}, {"org_role": "admin"}, {"is_active": "on", "role": "super_admin"}):
            c.post(reverse("staff_edit", args=[self.admin_b.pk]), {"full_name": "Bob", "email": "bob@org-b.test", "role": "admin", "status": "active", **extra})
        b = User.objects.get(pk=self.admin_b.pk)
        self.assertFalse(b.is_superuser)
        self.assertFalse(PlatformOwner.objects.filter(user=b).exists())

    def test_platform_owner_rows_cannot_be_created_through_any_http_route(self):
        c = self.client_for(self.admin_b)
        before = PlatformOwner.objects.count()
        for url in ("/platform/", "/admin/tenancy/platformowner/add/", "/organisation/"):
            c.post(url, {"user": self.admin_b.pk, "is_active": "on"})
        self.assertEqual(PlatformOwner.objects.count(), before)

    def test_membership_cannot_be_changed_from_organisation_screens(self):
        c = self.client_for(self.admin_b)
        m = OrganizationMembership.objects.get(user=self.admin_b)
        c.post(reverse("staff_edit", args=[self.admin_b.pk]), {"full_name": "Bob", "email": "bob@org-b.test", "role": "admin", "status": "active",
                                                               "organization": self.a.pk, "organization_id": self.a.pk})
        m.refresh_from_db()
        self.assertEqual(m.organization_id, self.b.pk)

    def test_tenancy_models_are_not_exposed_in_the_organisation_admins_hands(self):
        c = self.client_for(self.admin_b)
        for path in ("/admin/tenancy/organization/", "/admin/tenancy/organizationmembership/", "/admin/tenancy/platformowner/"):
            self.assertNotEqual(c.get(path).status_code, 200, path)

    def test_a_member_cannot_reach_organisation_admin_pages(self):
        with organization_context(self.a):
            u = User.objects.create_user("member_a", password="pw")
        for url in (reverse("orgadmin:org_dashboard"),):
            self.assertEqual(self.client_for(u).get(url).status_code, 404)
        self.assertEqual(self.client_for(u).post(reverse("orgadmin:api_key_issue")).status_code, 404)

    def test_no_hardcoded_platform_owner_or_default_password_exists(self):
        import pathlib
        import re
        root = pathlib.Path(__file__).resolve().parents[1]
        hits = []
        for p in list((root / "tenancy").rglob("*.py")) + list((root / "crm" / "management").rglob("*.py")):
            if p.name.startswith("tests"):
                continue
            for i, line in enumerate(p.read_text().splitlines(), 1):
                if re.search(r"(?i)(password|secret|api_key)\s*=\s*[\"'][^\"']{6,}[\"']", line) and "os.environ" not in line and "help" not in line.lower():
                    hits.append(f"{p.name}:{i}: {line.strip()[:80]}")
        self.assertEqual(hits, [])


class AdminLoginTests(TwoOrgBase):
    def test_non_owner_cannot_sign_in_to_django_admin_even_with_staff_and_superuser_flags(self):
        from django.test import Client
        with organization_context(self.a):
            User.objects.create_user("flagged_admin", password="Flag-pass-1!", is_staff=True, is_superuser=True)
        c = Client()
        r = c.post("/admin/login/?next=/admin/", {"username": "flagged_admin", "password": "Flag-pass-1!", "next": "/admin/"})
        self.assertEqual(r.status_code, 200)                       # the form is re-displayed with an error
        self.assertIn("Only the platform owner", r.content.decode())
        self.assertNotIn("_auth_user_id", c.session)

    def test_platform_owner_can_sign_in_to_django_admin(self):
        from django.test import Client
        with organization_context(self.a):
            owner = User.objects.create_user("real_owner", password="Own-pass-1!", is_staff=True, is_superuser=True)
        PlatformOwner.objects.create(user=owner)
        c = Client()
        r = c.post("/admin/login/?next=/admin/", {"username": "real_owner", "password": "Own-pass-1!", "next": "/admin/"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get("/admin/").status_code, 200)


class BackfillNullOrganizationsCommandTests(TwoOrgBase):
    def test_dry_run_changes_nothing_and_apply_only_touches_null_rows(self):
        from io import StringIO
        from django.core.management import call_command
        with platform_scope():
            from crm.models import Contact
            orphan = Contact.objects.create(name="Orphan", phone="9100000001", phone_normalized="9100000001")
            Contact.all_orgs.filter(pk=orphan.pk).update(organization=None)
        out = StringIO()
        call_command("backfill_null_organizations", "--org=org-a", stdout=out)
        self.assertIn("dry run", out.getvalue())
        self.assertIsNone(Contact.all_orgs.get(pk=orphan.pk).organization_id)
        call_command("backfill_null_organizations", "--org=org-a", "--apply", stdout=out)
        self.assertEqual(Contact.all_orgs.get(pk=orphan.pk).organization_id, self.a.pk)
        self.assertEqual(Contact.all_orgs.get(pk=self.contact_b.pk).organization_id, self.b.pk)      # never rewritten
