"""Platform console + subscriptions: behaviour tests (real HTTP, enforce mode)."""
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from crm.models import Lead, Setting, StaffProfile
from tenancy.context import organization_context, platform_scope
from tenancy.models import (Organization, OrganizationApiKey, OrganizationMembership, OrganizationSubscription, Package, PlatformAuditLog,
                            PlatformOwner)
from .tests_isolation import make_admin, make_org

User = get_user_model()


@override_settings(TENANCY_MODE="enforce", ATTENDANCE_ENFORCED=False)
class PlatformBase(TestCase):
    tenancy_no_default_org = True

    @classmethod
    def setUpTestData(cls):
        cls.gw = Organization.objects.get(slug="growwex")
        with organization_context(cls.gw):
            cls.owner = User.objects.create_user("owner", password="pw", email="owner@x.test", is_staff=True, is_superuser=True)
        PlatformOwner.objects.create(user=cls.owner)
        cls.crm_pkg = Package.objects.get(code="crm")
        cls.suite = Package.objects.get(code="suite")

    def owner_client(self):
        c = Client()
        c.force_login(self.owner)
        # Sensitive owner actions need a recent password + authenticator confirmation (tenancy/owner_security.reauth_required);
        # these business-logic tests start from a freshly confirmed session. The step-up itself is covered in tests_owner_security.
        import time
        from . import security
        session = c.session
        session[security.SESSION_REAUTH_AT] = time.time()
        session.save()
        return c

    def r_creds(self, client, **over):
        """Create via the wizard and return the one-time credentials from the RESPONSE (they are never stored anywhere)."""
        r = client.post(reverse("platform:organisation_create"), self.wizard_data(**over))
        assert r.status_code == 200 and r.context["onboarding"], r.status_code
        return r.context["onboarding"]

    def wizard_data(self, **over):
        d = {"name": "Acme Finance", "slug": "", "lead_prefix": "ac", "contact_person": "Ravi", "email": "ravi@acme.test", "phone": "9000000000",
             "address": "Kota", "industry": "Loans", "admin_username": "acme_admin", "admin_email": "admin@acme.test",
             "admin_first_name": "Asha", "admin_last_name": "K", "package": self.crm_pkg.pk, "sub_status": "active",
             "start_date": timezone.localdate().isoformat(), "duration_days": 30, "user_limit": 3, "company_name": "",
             "generate_api_key": "on"}
        d.update(over)
        return d


class WizardTests(PlatformBase):
    def test_wizard_creates_a_usable_organisation(self):
        r = self.owner_client().post(reverse("platform:organisation_create"), self.wizard_data())
        self.assertEqual(r.status_code, 200, r.context and r.context.get("form") and r.context["form"].errors)
        self.assertTrue(r.context["onboarding"]["password"])
        org = Organization.objects.get(slug="acme-finance")
        self.assertEqual((org.lead_prefix, org.status), ("AC", "active"))
        self.assertTrue(org.org_code.startswith("ORG-"))
        sub = OrganizationSubscription.objects.get(organization=org)
        self.assertEqual((sub.package_id, sub.user_limit), (self.crm_pkg.pk, 3))
        self.assertEqual((sub.expiry_date - sub.start_date).days, 30)
        with organization_context(org):
            self.assertEqual(Setting.objects.get(key="company_name").value, "Acme Finance")
            admin = User.objects.get(username="acme_admin")
        self.assertEqual(OrganizationMembership.objects.get(user=admin).organization_id, org.pk)
        self.assertEqual(OrganizationMembership.objects.get(user=admin).org_role, "admin")
        self.assertTrue(OrganizationApiKey.objects.filter(organization=org).exists())
        self.assertTrue(PlatformAuditLog.objects.filter(action="org_created", organization=org).exists())

    def test_new_admin_can_sign_in_and_use_the_crm_immediately(self):
        c = self.owner_client()
        creds = self.r_creds(c)
        fresh = Client()
        self.assertTrue(fresh.login(username=creds["username"], password=creds["password"]))
        for name in ("dashboard", "all_leads", "contacts", "staff_list"):
            self.assertEqual(fresh.get(reverse(name)).status_code, 200, name)

    def test_credentials_are_shown_once(self):
        c = self.owner_client()
        r = c.post(reverse("platform:organisation_create"), self.wizard_data())
        self.assertContains(r, "shown only once")
        org = Organization.objects.get(slug="acme-finance")
        again = c.get(reverse("platform:organisation_detail", args=[org.pk]))
        self.assertNotContains(again, "shown only once")
        self.assertNotIn("tenancy.onboarding", c.session)                      # never written to the session
        password = r.context["onboarding"]["password"]
        from django.contrib.sessions.models import Session
        self.assertFalse(any(password in str(sess.get_decoded()) for sess in Session.objects.all()))
        self.assertFalse(any(password in (log.detail or "") for log in PlatformAuditLog.objects.all()))

    def test_duplicates_and_bad_input_are_rejected_with_no_partial_creation(self):
        c = self.owner_client()
        c.post(reverse("platform:organisation_create"), self.wizard_data())
        r = c.post(reverse("platform:organisation_create"), self.wizard_data(admin_username="other", admin_email="o@x.test"))
        self.assertEqual(r.status_code, 200)
        self.assertIn("slug", r.context["form"].errors)
        r = c.post(reverse("platform:organisation_create"), self.wizard_data(name="Second", admin_email="admin@acme.test"))
        self.assertIn("admin_email", r.context["form"].errors)
        r = c.post(reverse("platform:organisation_create"), self.wizard_data(name="Third", admin_username="acme_admin", admin_email="t@x.test"))
        self.assertIn("admin_username", r.context["form"].errors)
        r = c.post(reverse("platform:organisation_create"), self.wizard_data(name="Fourth", lead_prefix="1"))
        self.assertIn("lead_prefix", r.context["form"].errors)
        self.assertEqual(Organization.objects.filter(slug__in=["second", "third", "fourth"]).count(), 0)

    def test_new_organisation_starts_empty_and_isolated_from_growwex(self):
        with organization_context(self.gw):
            Lead.objects.create(customer_name="Growwex Only", contact_number="9888888888", work_profile="x", income="1", requirement="r",
                                loan_amount=1, bank_calling="x")
        c = self.owner_client()
        creds = self.r_creds(c)
        fresh = Client()
        fresh.login(username=creds["username"], password=creds["password"])
        self.assertNotContains(fresh.get(reverse("all_leads")), "Growwex Only")

    def test_user_limit_is_enforced(self):
        c = self.owner_client()
        creds = self.r_creds(c, user_limit=1)
        admin = Client()
        admin.login(username=creds["username"], password=creds["password"])
        r = admin.post(reverse("staff_add"), {"full_name": "New Person", "email": "new@acme.test", "password": "Xk9!mq2LzP7", "role": "sales_executive",
                                              "status": "active"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "user(s) and all of them are in use")


class LifecycleTests(PlatformBase):
    def setUp(self):
        self.a = make_org("Alpha Org", "alpha", "AL")
        self.admin = make_admin(self.a, "alpha_admin")
        OrganizationSubscription.objects.create(organization=self.a, package=self.suite, user_limit=10, start_date=timezone.localdate())

    def post(self, name, *args, **data):
        return self.owner_client().post(reverse(name, args=list(args)), data)

    def test_suspend_blocks_users_activate_restores(self):
        user = Client()
        user.force_login(self.admin)
        self.assertEqual(user.get(reverse("dashboard")).status_code, 200)
        self.post("platform:organisation_status", self.a.pk, "suspend", reason="non-payment")
        self.a.refresh_from_db()
        self.assertEqual((self.a.status, self.a.suspended_reason), ("suspended", "non-payment"))
        self.assertEqual(user.get(reverse("dashboard")).status_code, 403)
        self.post("platform:organisation_status", self.a.pk, "activate")
        self.assertEqual(user.get(reverse("dashboard")).status_code, 200)

    def test_archive_keeps_every_record(self):
        with organization_context(self.a):
            Lead.objects.create(customer_name="Keep Me", contact_number="9123412345", work_profile="x", income="1", requirement="r", loan_amount=1,
                                bank_calling="x")
        self.post("platform:organisation_status", self.a.pk, "archive")
        self.a.refresh_from_db()
        self.assertEqual(self.a.status, "archived")
        self.assertIsNotNone(self.a.archived_at)
        self.assertEqual(Lead.all_orgs.filter(organization=self.a).count(), 1)         # nothing deleted
        user = Client()
        user.force_login(self.admin)
        self.assertEqual(user.get(reverse("dashboard")).status_code, 403)
        self.assertEqual(self.owner_client().post(reverse("platform:workspace_open", args=[self.a.pk])).status_code, 404)   # not enterable
        self.post("platform:organisation_status", self.a.pk, "activate")
        self.assertEqual(user.get(reverse("dashboard")).status_code, 200)

    def test_status_changes_are_audited(self):
        self.post("platform:organisation_status", self.a.pk, "suspend")
        self.assertTrue(PlatformAuditLog.objects.filter(action="org_suspended", organization=self.a, actor=self.owner).exists())

    def test_status_change_requires_post(self):
        self.assertEqual(self.owner_client().get(reverse("platform:organisation_status", args=[self.a.pk, "suspend"])).status_code, 405)

    def test_assigning_a_package_keeps_history_and_changes_products(self):
        r = self.post("platform:organisation_subscription", self.a.pk, package=self.crm_pkg.pk, status="active",
                      start_date=timezone.localdate().isoformat(), expiry_date="", user_limit=7)
        self.assertEqual(r.status_code, 302)
        subs = OrganizationSubscription.objects.filter(organization=self.a)
        self.assertEqual(subs.count(), 2)
        self.assertEqual(subs.filter(status="active").get().package_id, self.crm_pkg.pk)
        self.assertEqual(subs.filter(status="cancelled").count(), 1)

    def test_engage_is_blocked_without_the_engage_product_and_open_with_it(self):
        user = Client()
        user.force_login(self.admin)
        self.assertNotEqual(user.get("/engage/").status_code, 403)                      # suite includes engage
        self.post("platform:organisation_subscription", self.a.pk, package=self.crm_pkg.pk, status="active",
                  start_date=timezone.localdate().isoformat(), expiry_date="", user_limit=7)
        self.assertEqual(user.get("/engage/").status_code, 403)                         # CRM-only package
        self.assertEqual(user.get(reverse("dashboard")).status_code, 200)               # CRM still works

    def test_expired_subscription_removes_products(self):
        from tenancy.packages import products_for
        OrganizationSubscription.objects.filter(organization=self.a).update(expiry_date=timezone.localdate() - timezone.timedelta(days=1))
        self.assertEqual(products_for(self.a.pk), set())

    def test_membership_actions(self):
        m = OrganizationMembership.objects.get(user=self.admin)
        self.post("platform:membership_action", m.pk, "toggle_active")
        m.refresh_from_db()
        self.assertFalse(m.is_active)
        self.post("platform:membership_action", m.pk, "toggle_active")
        self.post("platform:membership_action", m.pk, "toggle_admin")
        m.refresh_from_db()
        self.assertEqual(m.org_role, "member")

    def test_platform_owner_membership_cannot_be_altered_from_the_console(self):
        m = OrganizationMembership.objects.get(user=self.owner)
        self.post("platform:membership_action", m.pk, "toggle_active")
        m.refresh_from_db()
        self.assertTrue(m.is_active)


class ListingTests(PlatformBase):
    def setUp(self):
        for i in range(23):
            make_org(f"Org {i:02d}", f"org-{i:02d}", f"{chr(65 + i // 26)}{chr(65 + i % 26)}X")
        Organization.objects.filter(slug="org-03").update(status="suspended", industry="Insurance")

    def test_pagination_is_ten_per_page(self):
        c = self.owner_client()
        r = c.get(reverse("platform:organisations"))
        self.assertEqual(len(r.context["page"]), 10)
        self.assertEqual(r.context["page"].paginator.count, 24)          # 23 + Growwex
        self.assertEqual(len(c.get(reverse("platform:organisations"), {"page": 3}).context["page"]), 4)

    def test_every_platform_listing_ignores_page_size_parameters(self):
        c = self.owner_client()
        evade = {"per_page": 200, "page_size": 500, "limit": 1000, "size": 1000, "all": 1}
        for name in ("organisations", "users", "subscriptions", "packages", "payments", "activity"):
            r = c.get(reverse("platform:" + name), evade)
            self.assertEqual(r.status_code, 200, name)
            self.assertLessEqual(len(r.context["page"]), 10, name)
        r = c.get(reverse("platform:organisations"), {**evade, "page": 3})
        self.assertEqual(len(r.context["page"]), 4)               # last page short: 24 organisations = 10 + 10 + 4, nothing invented
        seen = []
        for n in (1, 2, 3):
            seen += [o.pk for o in c.get(reverse("platform:organisations"), {**evade, "page": n}).context["page"]]
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(len(seen), 24)

    def test_search_filter_and_sort(self):
        c = self.owner_client()
        r = c.get(reverse("platform:organisations"), {"q": "Org 07"})
        self.assertEqual([o.slug for o in r.context["page"]], ["org-07"])
        r = c.get(reverse("platform:organisations"), {"status": "suspended"})
        self.assertEqual([o.slug for o in r.context["page"]], ["org-03"])
        r = c.get(reverse("platform:organisations"), {"industry": "insur"})
        self.assertEqual([o.slug for o in r.context["page"]], ["org-03"])
        r = c.get(reverse("platform:organisations"), {"sort": "name"})
        self.assertEqual(r.context["page"][0].name, "Growwex" if "Growwex" < "Org 00" else "Org 00")
        r = c.get(reverse("platform:organisations"), {"package": "crm-engage"})
        self.assertEqual([o.slug for o in r.context["page"]], ["growwex"])

    def test_empty_states_render(self):
        c = self.owner_client()
        r = c.get(reverse("platform:organisations"), {"q": "zzzz-nothing"})
        self.assertContains(r, "No organisations match")
        self.assertEqual(c.get(reverse("platform:payments")).status_code, 200)
        self.assertEqual(c.get(reverse("platform:activity")).status_code, 200)

    def test_every_platform_page_renders_for_the_owner(self):
        c = self.owner_client()
        org = Organization.objects.get(slug="org-05")
        for name, args in (("overview", []), ("organisations", []), ("organisation_create", []), ("organisation_detail", [org.pk]),
                           ("organisation_edit", [org.pk]), ("organisation_subscription", [org.pk]), ("organisation_users", [org.pk]),
                           ("users", []), ("subscriptions", []), ("packages", []), ("package_create", []), ("payments", []),
                           ("activity", []), ("settings", [])):
            self.assertEqual(c.get(reverse(f"platform:{name}", args=args)).status_code, 200, name)


class PlatformAccessControlTests(PlatformBase):
    def test_every_platform_url_is_closed_to_non_owners(self):
        a = make_org("Closed Org", "closed", "CL")
        admin = make_admin(a, "closed_admin")
        c = Client()
        c.force_login(admin)
        anon = Client()
        pk = a.pk
        urls = [reverse("platform:overview"), reverse("platform:organisations"), reverse("platform:organisation_create"),
                reverse("platform:organisation_detail", args=[pk]), reverse("platform:organisation_edit", args=[pk]),
                reverse("platform:organisation_subscription", args=[pk]), reverse("platform:organisation_users", args=[pk]),
                reverse("platform:users"), reverse("platform:subscriptions"), reverse("platform:packages"), reverse("platform:package_create"),
                reverse("platform:payments"), reverse("platform:activity"), reverse("platform:settings")]
        posts = [reverse("platform:organisation_status", args=[pk, "suspend"]), reverse("platform:workspace_open", args=[pk]),
                 reverse("platform:workspace_exit"), reverse("platform:membership_action", args=[1, "toggle_active"])]
        for u in urls:
            self.assertEqual(c.get(u).status_code, 403, u)
            self.assertIn(anon.get(u).status_code, (302, 404), u)
        for u in posts:
            self.assertEqual(c.post(u).status_code, 403, u)
        a.refresh_from_db()
        self.assertEqual(a.status, "active")

    def test_org_admin_cannot_create_organisations_or_change_packages(self):
        a = make_org("Closed Org", "closed", "CL")
        admin = make_admin(a, "closed_admin")
        c = Client()
        c.force_login(admin)
        before = Organization.objects.count()
        c.post(reverse("platform:organisation_create"), self.wizard_data())
        c.post(reverse("platform:organisation_subscription", args=[a.pk]), {"package": self.suite.pk, "status": "active", "start_date": "2026-01-01", "user_limit": 999})
        self.assertEqual(Organization.objects.count(), before)
        self.assertFalse(OrganizationSubscription.objects.filter(user_limit=999).exists())

    def test_global_settings_save_and_validate(self):
        c = self.owner_client()
        r = c.post(reverse("platform:settings"), {"default_package": "suite", "default_trial_days": "30", "send_onboarding_email": "on",
                                                   "platform_support_email": "help@x.test"})
        self.assertEqual(r.status_code, 302)
        from tenancy.models import get_platform_setting
        self.assertEqual(get_platform_setting("default_trial_days"), "30")
        c.post(reverse("platform:settings"), {"default_package": "suite", "default_trial_days": "abc"})
        self.assertEqual(get_platform_setting("default_trial_days"), "30")
        self.assertTrue(PlatformAuditLog.objects.filter(action="platform_settings_changed").exists())

    def test_package_crud(self):
        c = self.owner_client()
        r = c.post(reverse("platform:package_create"), {"code": "erp-plus", "name": "ERP Plus", "products": ["erp", "crm"],
                                                         "default_user_limit": 20, "is_active": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Package.objects.get(code="erp-plus").products, ["erp", "crm"] if Package.objects.get(code="erp-plus").products[0] == "erp" else ["crm", "erp"])
        pk = Package.objects.get(code="erp-plus").pk
        c.post(reverse("platform:package_edit", args=[pk]), {"code": "changed", "name": "ERP Plus", "products": ["erp"], "default_user_limit": 20})
        self.assertEqual(Package.objects.get(pk=pk).code, "erp-plus")                   # code is immutable


class OrgAdminDashboardApiKeyTests(PlatformBase):
    def setUp(self):
        self.a = make_org("Dash A", "dash-a", "DA")
        self.b = make_org("Dash B", "dash-b", "DB")
        self.admin_a, self.admin_b = make_admin(self.a, "da_admin"), make_admin(self.b, "db_admin")
        for org in (self.a, self.b):
            OrganizationSubscription.objects.create(organization=org, package=self.suite, user_limit=10, start_date=timezone.localdate())
        with organization_context(self.a):
            self.member_a = User.objects.create_user("da_member", password="pw")
            StaffProfile.objects.get_or_create(user=self.member_a)

    def client_for(self, u):
        c = Client()
        c.force_login(u)
        return c

    def test_org_admin_sees_only_their_organisation(self):
        r = self.client_for(self.admin_a).get(reverse("orgadmin:org_dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Dash A")
        self.assertNotContains(r, "Dash B")
        self.assertNotContains(r, "db_admin")
        self.assertEqual(r.context["users_limit"], 10)

    def test_regular_members_get_404(self):
        self.assertEqual(self.client_for(self.member_a).get(reverse("orgadmin:org_dashboard")).status_code, 404)

    def test_api_key_issue_shows_once_rotates_and_revokes(self):
        c = self.client_for(self.admin_a)
        r = c.post(reverse("orgadmin:api_key_issue"), follow=True)
        raw = r.context["new_key"]
        self.assertTrue(raw.startswith("gwx_"))
        self.assertIsNone(c.get(reverse("orgadmin:org_dashboard")).context["new_key"])          # not shown again
        self.assertNotIn(raw, OrganizationApiKey.objects.get().key_hash)               # only the hash is stored
        r2 = Client().post(reverse("api_lead_create"), data="{}", content_type="application/json", HTTP_X_N8N_API_KEY=raw)
        self.assertEqual(r2.status_code, 400)                                           # authenticated (payload invalid)
        raw2 = c.post(reverse("orgadmin:api_key_issue"), follow=True).context["new_key"]
        r3 = Client().post(reverse("api_lead_create"), data="{}", content_type="application/json", HTTP_X_N8N_API_KEY=raw)
        self.assertEqual(r3.status_code, 401)                                           # rotated: old key dead
        key = OrganizationApiKey.objects.get(revoked_at__isnull=True)
        c.post(reverse("orgadmin:api_key_revoke"))
        r4 = Client().post(reverse("api_lead_create"), data="{}", content_type="application/json", HTTP_X_N8N_API_KEY=raw2)
        self.assertEqual(r4.status_code, 401)

    def test_admin_cannot_revoke_another_organisations_key(self):
        from tenancy.apikeys import issue_key
        issue_key(self.b)
        key_b = OrganizationApiKey.objects.get(organization=self.b)
        r = self.client_for(self.admin_a).post(reverse("orgadmin:api_key_revoke"), {"id": key_b.pk, "organization": self.b.pk})
        self.assertEqual(r.status_code, 302)          # revokes only the caller's own (none here)
        key_b.refresh_from_db()
        self.assertIsNone(key_b.revoked_at)

    def test_sidebar_links_follow_roles(self):
        owner_page = self.owner_client().get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("platform:overview"), owner_page)
        admin_page = self.client_for(self.admin_a).get(reverse("dashboard")).content.decode()
        self.assertNotIn("/platform/", admin_page)
        self.assertIn(reverse("orgadmin:org_dashboard"), admin_page)
        member_page = self.client_for(self.member_a).get(reverse("dashboard")).content.decode()
        self.assertNotIn(reverse("orgadmin:org_dashboard"), member_page)


class OrgAdminDashboardTests(PlatformBase):
    def setUp(self):
        self.a = make_org("Alpha", "alpha", "AL")
        self.b = make_org("Beta", "beta", "BE")
        self.adm_a = make_admin(self.a, "adm_a")
        self.adm_b = make_admin(self.b, "adm_b")
        for org in (self.a, self.b):
            OrganizationSubscription.objects.create(organization=org, package=self.suite, user_limit=10, start_date=timezone.localdate())
        with organization_context(self.a):
            self.staff_a = User.objects.create_user("plain_a", password="pw")
            StaffProfile.objects.get_or_create(user=self.staff_a)

    def login(self, user):
        c = Client()
        c.force_login(user)
        return c

    def test_admin_sees_only_their_own_organisation(self):
        r = self.login(self.adm_a).get(reverse("orgadmin:org_dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Alpha")
        self.assertNotContains(r, "Beta")
        self.assertNotContains(r, "adm_b")

    def test_non_admin_member_gets_404(self):
        self.assertEqual(self.login(self.staff_a).get(reverse("orgadmin:org_dashboard")).status_code, 404)

    def test_api_key_lifecycle_is_per_organisation_and_audited(self):
        c = self.login(self.adm_a)
        r = c.post(reverse("orgadmin:api_key_issue"))
        self.assertContains(r, "shown only once")
        from django.contrib.sessions.models import Session
        raw = r.context["new_key"]
        self.assertTrue(raw.startswith("gwx_"))
        self.assertFalse(any(raw in str(sess.get_decoded()) for sess in Session.objects.all()))       # not stored in the session
        self.assertFalse(OrganizationApiKey.objects.filter(key_hash=raw).exists())                    # the database holds only the hash
        self.assertEqual(OrganizationApiKey.objects.filter(organization=self.a, revoked_at__isnull=True).count(), 1)
        self.assertEqual(OrganizationApiKey.objects.filter(organization=self.b).count(), 0)
        c.post(reverse("orgadmin:api_key_issue"))
        self.assertEqual(OrganizationApiKey.objects.filter(organization=self.a, revoked_at__isnull=True).count(), 1)     # replaced, not stacked
        c.post(reverse("orgadmin:api_key_revoke"))
        self.assertEqual(OrganizationApiKey.objects.filter(organization=self.a, revoked_at__isnull=True).count(), 0)
        self.assertTrue(PlatformAuditLog.objects.filter(action="org_api_key_issued", organization=self.a).exists())

    def test_admin_b_cannot_revoke_or_see_org_a_keys(self):
        from tenancy.apikeys import issue_key
        issue_key(self.a)
        self.login(self.adm_b).post(reverse("orgadmin:api_key_revoke"))
        self.assertEqual(OrganizationApiKey.objects.filter(organization=self.a, revoked_at__isnull=True).count(), 1)

    def test_sidebar_links_follow_role(self):
        body = self.login(self.adm_a).get(reverse("dashboard")).content.decode()
        self.assertIn(reverse("orgadmin:org_dashboard"), body)
        self.assertNotIn("/platform/", body)
        body = self.login(self.staff_a).get(reverse("dashboard")).content.decode()
        self.assertNotIn(reverse("orgadmin:org_dashboard"), body)
        body = self.owner_client().get(reverse("dashboard")).content.decode()
        self.assertIn("/platform/", body)

    def test_staff_list_and_staff_create_stay_inside_the_organisation(self):
        r = self.login(self.adm_a).get(reverse("staff_list"))
        self.assertContains(r, "plain_a")
        self.assertNotContains(r, "adm_b")
        self.login(self.adm_a).post(reverse("staff_add"), {"full_name": "Fresh Face", "email": "fresh@alpha.test", "password": "Xk9!mq2LzP7",
                                                            "role": "sales_executive", "status": "active"})
        m = OrganizationMembership.objects.get(user__email="fresh@alpha.test")
        self.assertEqual(m.organization_id, self.a.pk)


class WizardHtmlTests(PlatformBase):
    def test_every_wizard_field_is_rendered_exactly_once(self):
        """Regression: a template substring match once rendered `name` and `email` twice and the empty copy won on submit."""
        import re
        from tenancy.forms import WizardForm
        html = self.owner_client().get(reverse("platform:organisation_create")).content.decode()
        for name in WizardForm.base_fields:
            n = len(re.findall(rf'<(?:input|select|textarea)[^>]*\bname="{name}"', html))
            self.assertEqual(n, 1, f"field {name} rendered {n} times")


class SupportModeBannerTests(PlatformBase):
    def test_banner_appears_in_the_crm_and_the_console_only_while_inside_a_workspace(self):
        a = make_org("Banner Org", "banner", "BN")
        c = self.owner_client()
        self.assertNotContains(c.get(reverse("dashboard")), "Support mode")
        c.post(reverse("platform:workspace_open", args=[a.pk]))
        self.assertContains(c.get(reverse("dashboard")), "inside Banner Org")
        self.assertContains(c.get(reverse("platform:overview")), "Support mode")
        c.post(reverse("platform:workspace_exit"))
        self.assertNotContains(c.get(reverse("dashboard")), "Support mode")
        self.assertNotContains(c.get(reverse("platform:overview")), "Support mode")

    def test_org_admin_never_sees_the_banner(self):
        a = make_org("Banner Org", "banner", "BN")
        admin = make_admin(a, "banner_admin")
        c = Client()
        c.force_login(admin)
        self.assertNotContains(c.get(reverse("dashboard")), "Support mode")
