"""
Run:  python manage.py test crm.tests_roles_permissions --settings=kota_money.settings_test

Roles & permissions: default roles, custom roles, the review/escalation rules, backend enforcement on direct URLs,
JSON endpoints, exports, imports and bulk actions, object-level (assigned vs all) access, privilege escalation,
Super Admin protection, and regression of pre-existing admin/staff accounts.
"""
import importlib
from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client, TestCase
from django.urls import reverse

from . import jobs, permissions as catalog, rbac, services, settings_store
from .models import AuditLog, BackgroundJob, Contact, Lead, Role, StaffProfile
from .tests_followups import FAST, contact, lead, login, mk

User = get_user_model()
_n = [0]


def custom_role(name, codes, active=True):
    """A custom role built directly (bypassing the UI) so enforcement tests don't depend on the role screens."""
    _n[0] += 1
    key = f"t-{_n[0]}"
    group = Group.objects.create(name=catalog.GROUP_PREFIX + key)
    role = Role.objects.create(key=key, name=name, group=group, is_active=active)
    group.permissions.set(rbac._ensure_permission_rows(list(codes)))
    return role


def person(username, role_or_key):
    """A staff member on the given role (a Role, or a shipped role key)."""
    u = mk(username)
    role = role_or_key if isinstance(role_or_key, Role) else Role.objects.get(key=role_or_key)
    rbac.apply_role(u, role)
    return User.objects.get(pk=u.pk)  # fresh object: no per-request caches carried over


def superuser(username="root"):
    u = User.objects.create_superuser(username=username, email=f"{username}@x.com", password="pw")
    return u


def fresh(user):
    return User.objects.get(pk=user.pk)


@FAST
class DefaultRolesTests(TestCase):
    def test_all_default_roles_exist_with_least_privilege(self):
        keys = set(Role.objects.filter(is_system=True).values_list("key", flat=True))
        self.assertEqual(keys, set(catalog.DEFAULT_ROLES))
        for key in ("super_admin", "admin"):
            r = Role.objects.get(key=key)
            self.assertTrue(r.admin_level and r.locked)
        for key, d in catalog.DEFAULT_ROLES.items():
            if not d["admin_level"]:
                self.assertEqual(rbac.group_codes(Role.objects.get(key=key)), frozenset(d["perms"]), key)
                self.assertNotIn("roles_manage", d["perms"])
                self.assertNotIn("settings_manage", d["perms"])

    def test_permission_rows_exist_for_every_catalogue_entry(self):
        from django.contrib.auth.models import Permission
        have = set(Permission.objects.filter(content_type__app_label="crm", content_type__model="accesscontrol")
                   .values_list("codename", flat=True))
        self.assertEqual(have, set(catalog.ALL_CODES))

    def test_new_accounts_are_sales_executives_not_admins(self):
        u = mk("newbie")
        self.assertEqual(u.staff_profile.role, StaffProfile.ROLE_STAFF)
        self.assertEqual(u.staff_profile.crm_role.key, "sales_executive")
        self.assertFalse(fresh(u).has_perm("crm.staff_view"))

    def test_superuser_is_super_admin_with_everything(self):
        su = superuser()
        self.assertEqual(su.staff_profile.crm_role.key, "super_admin")
        self.assertTrue(fresh(su).has_perm("crm.roles_manage"))
        self.assertEqual(rbac.display_role(fresh(su)), "Super Admin")

    def test_sales_executive_has_exactly_the_old_staff_abilities(self):
        sam = person("sam", "sales_executive")
        c = login(sam)
        self.assertEqual(c.get(reverse("lead_create")).status_code, 200)
        self.assertEqual(c.get(reverse("my_leads")).status_code, 200)
        self.assertEqual(c.get(reverse("contacts")).status_code, 200)
        self.assertEqual(c.get(reverse("followups")).status_code, 200)
        self.assertEqual(c.get(reverse("calling_dashboard")).status_code, 200)
        for name in ("staff_list", "import_list", "audit_log", "performance", "reports", "calling_devices", "holiday_list", "role_list"):
            self.assertEqual(c.get(reverse(name)).status_code, 403, name)

    def test_ensure_default_roles_never_overwrites_an_edited_role(self):
        mgr = Role.objects.get(key="manager")
        mgr.group.permissions.set(rbac._ensure_permission_rows(["leads_view"]))
        rbac.ensure_default_roles()
        self.assertEqual(rbac.group_codes(Role.objects.get(key="manager")), frozenset(["leads_view"]))

    def test_ensure_default_roles_recreates_a_missing_one(self):
        Role.objects.filter(key="viewer").delete()
        made = rbac.ensure_default_roles()
        self.assertEqual([r.key for r in made], ["viewer"])


@FAST
class MigrationMappingTests(TestCase):
    """The 0024 data migration: legacy accounts map to the role that preserves what they could do."""

    def _legacy(self, username, role, superuser_flag=False):
        u = User.objects.create_user(username=username, email=f"{username}@x.com", password="pw")
        User.objects.filter(pk=u.pk).update(is_superuser=superuser_flag)
        StaffProfile.objects.filter(user=u).update(role=role, crm_role=None)
        return u

    def test_seed_maps_without_promoting_anyone_and_keeps_passwords(self):
        mig = importlib.import_module("crm.migrations.0024_seed_default_roles")
        a = self._legacy("a", "admin")
        s = self._legacy("s", "staff")
        r = self._legacy("r", "staff", superuser_flag=True)
        hashes = dict(User.objects.values_list("pk", "password"))

        class Editor:
            connection = connection
        from django.apps import apps
        mig.seed(apps, Editor())
        key = lambda u: StaffProfile.objects.get(user=u).crm_role.key
        self.assertEqual((key(a), key(s), key(r)), ("admin", "sales_executive", "super_admin"))
        self.assertEqual(StaffProfile.objects.get(user=s).role, "staff")  # staff stay staff
        self.assertEqual(dict(User.objects.values_list("pk", "password")), hashes)

    def test_reverse_unlinks_everyone_and_keeps_users(self):
        mig = importlib.import_module("crm.migrations.0024_seed_default_roles")
        s = person("s", "sales_executive")
        before = User.objects.count()

        class Editor:
            connection = connection
        from django.apps import apps
        mig.unseed(apps, Editor())
        self.assertFalse(StaffProfile.objects.exclude(crm_role=None).exists())
        self.assertFalse(Role.objects.filter(is_system=True).exists())
        self.assertEqual(User.objects.count(), before)
        self.assertTrue(User.objects.filter(pk=s.pk).exists())


@FAST
class RoleScreensTests(TestCase):
    def setUp(self):
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        self.c = login(self.admin)
        self.payload = {"name": "Collections", "description": "Chase payments", "is_active": "on",
                        "perm": ["leads_view", "leads_edit", "followups_view"]}

    def post(self, step, **over):
        data = dict(self.payload, step=step, **over)
        return self.c.post(reverse("role_create"), data)

    def test_review_step_shows_summary_and_saves_nothing(self):
        r = self.post("review")
        self.assertTemplateUsed(r, "roles/role_review.html")
        self.assertFalse(Role.objects.filter(name="Collections").exists())

    def test_confirm_creates_role_group_permissions_and_audit(self):
        r = self.post("save")
        self.assertEqual(r.status_code, 302)
        role = Role.objects.get(name="Collections")
        self.assertFalse(role.is_system)
        self.assertEqual(rbac.group_codes(role), frozenset(self.payload["perm"]))
        self.assertTrue(AuditLog.objects.filter(action="role_created", target_id=str(role.pk)).exists())

    def test_unknown_permission_is_rejected(self):
        r = self.post("save", perm=["leads_view", "do_anything"])
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Role.objects.filter(name="Collections").exists())

    def test_name_must_be_unique_case_insensitively(self):
        self.post("save")
        r = self.post("save", name="collections")
        self.assertEqual(Role.objects.filter(name__iexact="collections").count(), 1)
        self.assertEqual(r.status_code, 200)
        r = self.post("save", name="manager")  # clashes with a shipped role
        self.assertFalse(Role.objects.filter(key__startswith="custom-manager").exists())

    def test_broad_permission_set_needs_explicit_confirmation(self):
        broad = list(catalog.ALL_CODES)
        r = self.post("save", perm=broad)
        self.assertTemplateUsed(r, "roles/role_review.html")
        self.assertFalse(Role.objects.filter(name="Collections").exists())
        r = self.post("save", perm=broad, confirm_broad="1")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(len(rbac.group_codes(Role.objects.get(name="Collections"))), len(catalog.ALL_CODES))

    def test_editing_shows_added_and_removed_and_revocation_applies(self):
        self.post("save")
        role = Role.objects.get(name="Collections")
        url = reverse("role_edit", args=[role.pk])
        data = dict(self.payload, perm=["leads_view", "contacts_view"], step="review")
        r = self.c.post(url, data)
        self.assertEqual(r.context["added"], ["View contacts assigned to them"])
        self.assertEqual(sorted(r.context["removed"]), ["Edit leads assigned to them", "View the Follow-ups page"])
        self.c.post(url, dict(data, step="save"))
        self.assertEqual(rbac.group_codes(Role.objects.get(pk=role.pk)), frozenset(["leads_view", "contacts_view"]))

    def test_admin_level_roles_are_protected(self):
        admin_role = Role.objects.get(key="admin")
        r = self.c.post(reverse("role_edit", args=[admin_role.pk]), dict(self.payload, step="save"))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.c.post(reverse("role_delete", args=[admin_role.pk])).status_code, 302)
        self.assertTrue(Role.objects.filter(key="admin").exists())
        self.c.post(reverse("role_toggle", args=[admin_role.pk]))
        self.assertTrue(Role.objects.get(key="admin").is_active)

    def test_shipped_roles_cannot_be_deleted_or_renamed(self):
        mgr = Role.objects.get(key="manager")
        self.c.post(reverse("role_delete", args=[mgr.pk]))
        self.assertTrue(Role.objects.filter(key="manager").exists())
        self.c.post(reverse("role_edit", args=[mgr.pk]), dict(name="Boss", description="x", is_active="on", perm=["leads_view"], step="save"))
        mgr.refresh_from_db()
        self.assertEqual(mgr.name, "Manager")
        self.assertEqual(rbac.group_codes(mgr), frozenset(["leads_view"]))

    def test_role_in_use_cannot_be_deleted_or_deactivated(self):
        role = custom_role("InUse", ["leads_view"])
        person("held", role)
        self.c.post(reverse("role_delete", args=[role.pk]))
        self.c.post(reverse("role_toggle", args=[role.pk]))
        role.refresh_from_db()
        self.assertTrue(Role.objects.filter(pk=role.pk).exists())
        self.assertTrue(role.is_active)

    def test_unused_custom_role_can_be_toggled_and_deleted(self):
        role = custom_role("Spare", ["leads_view"])
        self.c.post(reverse("role_toggle", args=[role.pk]))
        self.assertFalse(Role.objects.get(pk=role.pk).is_active)
        self.c.post(reverse("role_delete", args=[role.pk]))
        self.assertFalse(Role.objects.filter(pk=role.pk).exists())

    def test_role_endpoints_need_post_and_permission(self):
        role = custom_role("X", ["leads_view"])
        self.assertEqual(self.c.get(reverse("role_delete", args=[role.pk])).status_code, 405)
        sam = login(person("sam", "sales_executive"))
        for url in (reverse("role_list"), reverse("role_create"), reverse("role_edit", args=[role.pk])):
            self.assertEqual(sam.get(url).status_code, 403, url)
        for url in (reverse("role_toggle", args=[role.pk]), reverse("role_delete", args=[role.pk])):
            self.assertEqual(sam.post(url).status_code, 403, url)

    def test_next_redirect_is_local_only_and_preselects_the_new_role(self):
        r = self.post("save", next="/staff/add/")
        self.assertTrue(r["Location"].startswith("/staff/add/?role=custom-collections"))
        r = self.post("save", name="Other", next="https://evil.example/")
        self.assertEqual(r["Location"], reverse("role_list"))


@FAST
class RoleEscalationTests(TestCase):
    def test_role_editor_cannot_grant_permissions_they_lack(self):
        editor = person("ed", custom_role("Role editor", ["roles_view", "roles_manage", "leads_view"]))
        c = login(editor)
        r = c.post(reverse("role_create"), {"name": "Sneaky", "is_active": "on", "step": "save",
                                            "perm": ["leads_view", "settings_manage"]})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Role.objects.filter(name="Sneaky").exists())
        r = c.post(reverse("role_create"), {"name": "Fine", "is_active": "on", "step": "save", "perm": ["leads_view"]})
        self.assertEqual(r.status_code, 302)

    def test_role_editor_cannot_edit_a_role_more_powerful_than_themselves(self):
        strong = custom_role("Strong", ["leads_view", "settings_manage"])
        editor = person("ed", custom_role("Role editor", ["roles_view", "roles_manage", "leads_view"]))
        r = login(editor).post(reverse("role_edit", args=[strong.pk]),
                               {"name": "Strong", "is_active": "on", "step": "save", "perm": ["leads_view"]})
        self.assertEqual(r.status_code, 403)
        self.assertIn("settings_manage", rbac.group_codes(Role.objects.get(pk=strong.pk)))

    def test_view_only_role_viewer_cannot_post(self):
        role = custom_role("X", ["leads_view"])
        viewer = person("v", custom_role("Roles reader", ["roles_view"]))
        c = login(viewer)
        self.assertEqual(c.get(reverse("role_list")).status_code, 200)
        self.assertEqual(c.get(reverse("role_edit", args=[role.pk])).status_code, 200)
        r = c.post(reverse("role_edit", args=[role.pk]), {"name": "X", "step": "save", "is_active": "on", "perm": ["leads_view", "leads_edit"]})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(rbac.group_codes(role), frozenset(["leads_view"]))


def staff_post(target, role_key, **over):
    data = {"full_name": target.get_full_name() or target.username, "email": target.email, "phone": "",
            "role": role_key, "status": target.staff_profile.status}
    data.update(over)
    return data


@FAST
class StaffRoleAssignmentTests(TestCase):
    def setUp(self):
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        self.su = superuser("root")
        self.target = person("tgt", "sales_executive")

    def test_create_form_offers_the_roles_and_creates_with_the_chosen_one(self):
        c = login(self.admin)
        html = c.get(reverse("staff_add")).content.decode()
        for name in ("Manager", "Telecaller", "Read Only / Viewer", "Operations Executive", "Team Leader", "Sales Executive"):
            self.assertIn(name, html)
        self.assertNotIn(">Super Admin<", html)  # an Admin can't hand out Super Admin
        r = c.post(reverse("staff_add"), {"full_name": "New Tele", "email": "tele@x.com", "phone": "", "password": "Str0ng-pass-99!",
                                          "role": "telecaller", "status": "active"})
        self.assertEqual(r.status_code, 302)
        u = User.objects.get(email="tele@x.com")
        self.assertEqual(u.staff_profile.crm_role.key, "telecaller")
        self.assertEqual(u.staff_profile.role, StaffProfile.ROLE_STAFF)
        self.assertTrue(AuditLog.objects.filter(action="staff_created", target_id=str(u.pk)).exists())

    def test_custom_roles_appear_and_are_assignable(self):
        role = custom_role("Collections", ["leads_view"])
        c = login(self.admin)
        self.assertIn("Collections", c.get(reverse("staff_add")).content.decode())
        c.post(reverse("staff_edit", args=[self.target.pk]), staff_post(self.target, role.key))
        self.assertEqual(fresh(self.target).staff_profile.crm_role, role)
        self.assertEqual(rbac.effective_codenames(fresh(self.target)), frozenset(["leads_view"]))
        self.assertTrue(AuditLog.objects.filter(action="staff_role_changed", target_id=str(self.target.pk)).exists())

    def test_legacy_role_values_still_work(self):
        c = login(self.admin)
        r = c.post(reverse("staff_add"), {"full_name": "Old Style", "email": "old@x.com", "phone": "", "password": "Str0ng-pass-99!",
                                          "role": "staff", "status": "active"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(User.objects.get(email="old@x.com").staff_profile.crm_role.key, "sales_executive")

    def test_edit_page_shows_role_and_effective_permissions(self):
        r = login(self.admin).get(reverse("staff_edit", args=[self.target.pk]))
        self.assertEqual(r.context["effective_role"], "Sales Executive")
        self.assertEqual(r.context["effective_count"], len(catalog.DEFAULT_ROLES["sales_executive"]["perms"]))
        self.assertContains(r, "Effective permissions")

    def test_assigning_admin_sets_the_admin_flag_and_demoting_removes_it(self):
        c = login(self.admin)
        c.post(reverse("staff_edit", args=[self.target.pk]), staff_post(self.target, "admin"))
        self.assertEqual(fresh(self.target).staff_profile.role, StaffProfile.ROLE_ADMIN)
        self.assertTrue(fresh(self.target).has_perm("crm.roles_manage"))
        c.post(reverse("staff_edit", args=[self.target.pk]), staff_post(self.target, "viewer"))
        t = fresh(self.target)
        self.assertEqual((t.staff_profile.role, t.staff_profile.crm_role.key), (StaffProfile.ROLE_STAFF, "viewer"))
        self.assertFalse(t.has_perm("crm.roles_manage"))

    def test_admin_cannot_assign_super_admin_but_super_admin_can(self):
        login(self.admin).post(reverse("staff_edit", args=[self.target.pk]), staff_post(self.target, "super_admin"))
        self.assertFalse(fresh(self.target).is_superuser)
        self.assertEqual(fresh(self.target).staff_profile.crm_role.key, "sales_executive")
        login(self.su).post(reverse("staff_edit", args=[self.target.pk]), staff_post(self.target, "super_admin"))
        t = fresh(self.target)
        self.assertTrue(t.is_superuser)
        self.assertEqual(t.staff_profile.crm_role.key, "super_admin")

    def test_user_without_assign_permission_cannot_change_a_role_even_by_crafting_the_post(self):
        hr = person("hr", custom_role("HR", ["staff_view", "staff_edit"]))
        r = login(hr).post(reverse("staff_edit", args=[self.target.pk]), staff_post(self.target, "admin", full_name="Renamed Person"))
        self.assertEqual(r.status_code, 302)  # the rest of the edit is allowed ...
        t = fresh(self.target)
        self.assertEqual(t.first_name, "Renamed")
        self.assertEqual(t.staff_profile.crm_role.key, "sales_executive")  # ... the role is not
        self.assertEqual(t.staff_profile.role, StaffProfile.ROLE_STAFF)

    def test_assigner_cannot_hand_out_a_role_with_management_permissions_they_lack(self):
        assigner = person("asg", custom_role("Assigner", ["staff_view", "staff_edit", "staff_assign_role"]))
        c = login(assigner)
        html = c.get(reverse("staff_edit", args=[self.target.pk])).content.decode()
        self.assertNotIn(">Admin<", html)
        self.assertIn("Telecaller", html)  # everyday-data roles can be delegated
        c.post(reverse("staff_edit", args=[self.target.pk]), staff_post(self.target, "admin"))
        self.assertEqual(fresh(self.target).staff_profile.crm_role.key, "sales_executive")
        c.post(reverse("staff_edit", args=[self.target.pk]), staff_post(self.target, "telecaller"))
        self.assertEqual(fresh(self.target).staff_profile.crm_role.key, "telecaller")

    def test_nobody_can_change_their_own_role(self):
        me = person("me", custom_role("Self", ["staff_view", "staff_edit", "staff_assign_role", "leads_view"]))
        login(me).post(reverse("staff_edit", args=[me.pk]), staff_post(me, "viewer"))
        self.assertEqual(fresh(me).staff_profile.crm_role.name, "Self")
        # an admin can't demote themselves either (existing rule, same message)
        r = login(self.admin).post(reverse("staff_edit", args=[self.admin.pk]), staff_post(self.admin, "viewer"), follow=True)
        self.assertEqual(fresh(self.admin).staff_profile.role, StaffProfile.ROLE_ADMIN)
        self.assertIn("own admin role", " ".join(str(m) for m in r.context["messages"]))

    def test_inactive_role_is_not_offered(self):
        role = custom_role("Retired", ["leads_view"], active=False)
        self.assertNotIn("Retired", login(self.admin).get(reverse("staff_add")).content.decode())
        login(self.admin).post(reverse("staff_edit", args=[self.target.pk]), staff_post(self.target, role.key))
        self.assertNotEqual(fresh(self.target).staff_profile.crm_role, role)


@FAST
class AccountHierarchyTests(TestCase):
    def setUp(self):
        self.su = superuser("root")
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        self.staffer = person("sam", "sales_executive")

    def test_manager_style_role_cannot_touch_an_admin(self):
        hr = person("hr", custom_role("HR", ["staff_view", "staff_edit", "staff_delete"]))
        c = login(hr)
        self.assertEqual(c.get(reverse("staff_edit", args=[self.admin.pk])).status_code, 403)
        self.assertEqual(c.post(reverse("staff_toggle_status", args=[self.admin.pk])).status_code, 403)
        self.assertEqual(c.get(reverse("staff_remove", args=[self.admin.pk])).status_code, 403)
        self.assertEqual(c.post(reverse("staff_delete", args=[self.admin.pk])).status_code, 403)
        self.assertEqual(c.get(reverse("staff_edit", args=[self.staffer.pk])).status_code, 200)  # ordinary staff: fine
        self.assertEqual(fresh(self.admin).staff_profile.status, "active")

    def test_admin_cannot_touch_a_super_admin(self):
        c = login(self.admin)
        self.assertEqual(c.get(reverse("staff_edit", args=[self.su.pk])).status_code, 403)
        self.assertEqual(c.post(reverse("staff_toggle_status", args=[self.su.pk])).status_code, 403)
        self.assertEqual(c.post(reverse("staff_delete", args=[self.su.pk])).status_code, 403)
        self.assertTrue(fresh(self.su).is_superuser)

    def test_last_super_admin_cannot_be_demoted_or_deactivated(self):
        with self.assertRaises(rbac.LastSuperAdminError):
            rbac.assert_super_admin_survives(self.su, still_super=False)
        with self.assertRaises(rbac.LastSuperAdminError):
            rbac.assert_super_admin_survives(self.su, still_super=True, new_status="inactive")
        with self.assertRaises(services.LastAdminError):  # the existing last-admin handlers refuse it too
            services.assert_not_last_active_admin(self.su, new_status="inactive")

    def test_a_second_super_admin_makes_demotion_possible(self):
        other = superuser("root2")
        rbac.assert_super_admin_survives(self.su, still_super=False)  # does not raise
        c = login(other)
        r = c.post(reverse("staff_edit", args=[self.su.pk]), staff_post(self.su, "admin"))
        self.assertEqual(r.status_code, 302)
        s = fresh(self.su)
        self.assertFalse(s.is_superuser)
        self.assertEqual(s.staff_profile.crm_role.key, "admin")

    def test_super_admin_cannot_demote_the_last_super_admin_via_the_form(self):
        r = login(self.su).post(reverse("staff_edit", args=[self.su.pk]), staff_post(self.su, "admin"), follow=True)
        self.assertTrue(fresh(self.su).is_superuser)

    def test_bootstrap_command_requires_confirm_and_only_promotes_an_active_account(self):
        with self.assertRaises(CommandError):
            call_command("promote_super_admin", self.admin.username)
        out = StringIO()
        call_command("promote_super_admin", self.admin.username, "--confirm", stdout=out)
        a = fresh(self.admin)
        self.assertTrue(a.is_superuser)
        self.assertEqual(a.staff_profile.crm_role.key, "super_admin")
        self.assertTrue(AuditLog.objects.filter(action="role_assigned").exists())
        StaffProfile.objects.filter(user=self.staffer).update(status="inactive")
        with self.assertRaises(CommandError):
            call_command("promote_super_admin", self.staffer.username, "--confirm")


@FAST
class BackendEnforcementTests(TestCase):
    def setUp(self):
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        self.sam = person("sam", "sales_executive")

    def test_direct_url_access_is_forbidden_without_the_permission(self):
        c = login(self.sam)
        for name, kwargs in (("staff_list", {}), ("staff_add", {}), ("staff_detail", {"user_id": self.admin.pk}),
                             ("import_list", {}), ("import_new", {}), ("audit_log", {}), ("performance", {}),
                             ("document_analytics", {}), ("reports", {}), ("holiday_list", {}), ("calling_devices", {}),
                             ("calling_privileged_numbers", {}), ("attendance_events", {}), ("attendance_devices", {}),
                             ("staff_attendance", {}), ("staff_attendance_export", {}), ("staff_activity", {}),
                             ("document_settings", {}), ("segment_create", {}), ("bulk_assign", {})):
            self.assertEqual(c.get(reverse(name, kwargs=kwargs)).status_code, 403, name)

    def test_admin_reaches_every_one_of_those_urls(self):
        c = login(self.admin)
        for name in ("staff_list", "staff_add", "import_list", "audit_log", "performance", "reports", "holiday_list",
                     "calling_devices", "calling_privileged_numbers", "attendance_events", "attendance_devices",
                     "staff_attendance", "document_settings", "role_list"):
            self.assertEqual(c.get(reverse(name)).status_code, 200, name)

    def test_post_only_actions_are_forbidden_not_just_hidden(self):
        c = login(self.sam)
        victim = person("victim", "telecaller")
        self.assertEqual(c.post(reverse("staff_toggle_status", args=[victim.pk])).status_code, 403)
        self.assertEqual(c.post(reverse("staff_delete", args=[victim.pk])).status_code, 403)
        self.assertEqual(c.post(reverse("import_undo", args=[1])).status_code, 403)
        self.assertEqual(c.post(reverse("calling_device_toggle", args=[1])).status_code, 403)
        self.assertEqual(c.post(reverse("attendance_override")).status_code, 403)
        self.assertEqual(c.post(reverse("holiday_toggle", args=[1])).status_code, 403)
        self.assertEqual(fresh(victim).staff_profile.status, "active")

    def test_revoking_a_permission_applies_on_the_next_request(self):
        role = custom_role("Temp", ["leads_view", "leads_create"])
        c = login(person("t", role))
        self.assertEqual(c.get(reverse("lead_create")).status_code, 200)
        role.group.permissions.set(rbac._ensure_permission_rows(["leads_view"]))
        self.assertEqual(c.get(reverse("lead_create")).status_code, 403)
        self.assertEqual(c.get(reverse("my_leads")).status_code, 200)

    def test_granting_a_permission_applies_on_the_next_request(self):
        role = custom_role("Temp", ["leads_view"])
        c = login(person("t", role))
        self.assertEqual(c.get(reverse("staff_list")).status_code, 403)
        role.group.permissions.set(rbac._ensure_permission_rows(["leads_view", "staff_view"]))
        self.assertEqual(c.get(reverse("staff_list")).status_code, 200)

    def test_deactivated_role_signs_its_members_out_mid_session(self):
        role = custom_role("Temp", ["leads_view"])
        c = login(person("t", role))
        self.assertEqual(c.get(reverse("my_leads")).status_code, 200)
        Role.objects.filter(pk=role.pk).update(is_active=False)
        r = c.get(reverse("my_leads"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])
        self.assertEqual(c.get(reverse("my_leads")).status_code, 302)  # session really gone

    def test_deactivated_account_is_still_signed_out(self):
        c = login(self.sam)
        StaffProfile.objects.filter(user=self.sam).update(status="inactive")
        self.assertEqual(c.get(reverse("my_leads")).status_code, 302)
        self.assertEqual(c.get(reverse("staff_list")).status_code, 302)

    def test_role_with_no_permissions_can_sign_in_but_use_nothing(self):
        c = login(person("nobody", custom_role("Empty", [])))
        for name in ("my_leads", "all_leads", "contacts", "followups", "calling_dashboard", "lead_create", "staff_list"):
            self.assertEqual(c.get(reverse(name)).status_code, 403, name)

    def test_anonymous_users_are_sent_to_login(self):
        for name in ("staff_list", "role_list", "my_leads", "import_list"):
            r = Client().get(reverse(name))
            self.assertEqual(r.status_code, 302, name)
            self.assertIn("login", r["Location"])

    def test_json_endpoint_is_permission_checked_and_scoped(self):
        lead(self.sam, "Mine")
        lead(person("other", "sales_executive"), "Theirs")
        self.assertEqual(login(person("none", custom_role("Empty", []))).get(reverse("assignee_suggest"), {"q": "o"}).status_code, 403)
        r = login(self.sam).get(reverse("assignee_suggest"), {"q": "sam"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 200)
        names = [x.get("name", "") if isinstance(x, dict) else str(x) for x in r.json()["results"]]
        self.assertFalse(any("other" in n for n in names))

    def test_attendance_gate_still_applies_to_role_holders(self):
        from django.test import override_settings
        with override_settings(ATTENDANCE_ENFORCED=True):
            r = login(person("t", "sales_executive")).get(reverse("my_leads"))
            self.assertEqual(r.status_code, 302)
            self.assertIn("attendance", r["Location"])

    def test_settings_page_hides_and_refuses_admin_sections_for_non_admins(self):
        settings_store.set_setting("staff_can_export", False)
        c = login(self.sam)
        r = c.get(reverse("settings_page"), {"section": "leads"})
        self.assertEqual(r.context["section"], "account")
        c.post(reverse("settings_page") + "?section=leads", {"section": "leads", "staff_can_export": "on"})
        self.assertFalse(settings_store.get_bool("staff_can_export"))
        mgr = login(person("m", "manager"))  # Manager has no settings permission either
        self.assertEqual(mgr.get(reverse("settings_page"), {"section": "leads"}).context["section"], "account")
        self.assertEqual(login(self.admin).get(reverse("settings_page"), {"section": "leads"}).context["section"], "leads")


@FAST
class ExportImportBulkTests(TestCase):
    def setUp(self):
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        self.sam = person("sam", "sales_executive")
        lead(self.sam, "Mine")
        contact(self.sam, "MyContact")

    def test_exports_need_the_export_permission(self):
        for who, expect in (("viewer", 403), ("telecaller", 403), ("manager", 200), ("operations_executive", 200)):
            c = login(person(f"x-{who}", who))
            self.assertEqual(c.get(reverse("leads_export")).status_code, expect, who)
            self.assertEqual(c.get(reverse("contacts_export")).status_code, expect, who)
        self.assertEqual(login(self.admin).get(reverse("leads_export")).status_code, 200)

    def test_export_is_per_module(self):
        c = login(person("lx", custom_role("Lead exporter", ["leads_view_all", "leads_export", "contacts_view"])))
        self.assertEqual(c.get(reverse("leads_export")).status_code, 200)
        self.assertEqual(c.get(reverse("contacts_export")).status_code, 403)

    def test_legacy_staff_can_export_switch_applies_to_sales_executives_only(self):
        settings_store.set_setting("staff_can_export", True)
        self.assertEqual(login(self.sam).get(reverse("leads_export")).status_code, 200)
        self.assertEqual(login(person("tc", "telecaller")).get(reverse("leads_export")).status_code, 403)
        self.assertEqual(login(person("cr", custom_role("Custom", ["leads_view"]))).get(reverse("leads_export")).status_code, 403)

    def test_export_contains_only_visible_records(self):
        person("other", "sales_executive")
        lead(User.objects.get(username="other"), "NotYours")
        mgr = custom_role("Exporter", ["leads_view", "leads_export"])
        resp = login(person("e", mgr)).get(reverse("leads_export"))
        # the export is streamed (StreamingHttpResponse has no .content): join the chunks the browser would receive
        body = b"".join(resp.streaming_content).decode() if getattr(resp, "streaming", False) else resp.content.decode()
        self.assertNotIn("NotYours", body)

    def test_imports_are_limited_to_import_permission_and_undo_separately(self):
        ops = login(person("ops", "operations_executive"))
        self.assertEqual(ops.get(reverse("import_list")).status_code, 200)
        self.assertEqual(ops.get(reverse("import_new")).status_code, 200)
        self.assertEqual(ops.post(reverse("import_undo", args=[1])).status_code, 403)  # needs 'Undo imports'
        self.assertEqual(login(person("tc", "telecaller")).get(reverse("import_list")).status_code, 403)

    def test_bulk_actions_are_checked_per_action(self):
        mine = lead(self.sam, "Bulk")
        post = lambda c, action, **kw: c.post(reverse("bulk_action", args=["lead"]), dict({"action": action, "scope_type": "ids", "ids": [mine.pk]}, **kw))
        viewer = login(person("v", "viewer"))
        self.assertEqual(post(viewer, "status", status="new").status_code, 403)
        self.assertEqual(post(viewer, "delete").status_code, 403)
        self.assertEqual(post(login(self.sam), "delete").status_code, 403)       # delete needs 'Delete ANY lead'
        self.assertEqual(post(login(self.sam), "assign", to_user=self.admin.pk).status_code, 403)
        self.assertEqual(post(login(person("tc", "telecaller")), "transfer", to_user=self.admin.pk).status_code, 403)
        self.assertNotEqual(post(login(self.sam), "status", status="__invalid__").status_code, 403)  # edit right is enough for status (invalid value: no job is started)
        self.assertTrue(Lead.objects.filter(pk=mine.pk).exists())

    def test_bulk_assign_page_and_segment_actions_need_permissions(self):
        self.assertEqual(login(self.sam).get(reverse("bulk_assign")).status_code, 403)
        self.assertEqual(login(self.admin).get(reverse("bulk_assign"), {"model": "contact"}).status_code, 200)
        c = person("cm", "operations_executive")  # has segments_manage but not assign
        r = login(c).post(reverse("bulk_action", args=["contact"]), {"action": "assign", "scope_type": "ids", "ids": [1]})
        self.assertEqual(r.status_code, 403)

    def test_a_job_re_checks_permission_when_it_runs(self):
        mine = lead(self.sam, "Bulk")
        viewer = person("v", "viewer")
        job = services.new_job("delete", "Delete", 1, {"model": "lead", "scope": {"type": "ids", "ids": [mine.pk]}, "reason": ""}, viewer)
        jobs.execute_job(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.status, BackgroundJob.STATUS_FAILED)
        self.assertIn("no longer have permission", job.error)
        self.assertTrue(Lead.objects.filter(pk=mine.pk).exists())

    def test_bulk_scope_is_own_records_unless_edit_any(self):
        theirs = lead(person("o", "sales_executive"), "Theirs")
        mine = lead(self.sam, "Mine2")
        qs = Lead.objects.filter(pk__in=[theirs.pk, mine.pk])
        self.assertEqual(set(jobs.owned_only(Lead, qs, self.sam).values_list("pk", flat=True)), {mine.pk})
        mgr = person("m", "manager")
        self.assertEqual(jobs.owned_only(Lead, qs, mgr).count(), 2)


@FAST
class RecordLevelAccessTests(TestCase):
    """The CRM has no team model: scope is 'assigned to me' versus 'all'. Cross-user access is what is tested."""

    def setUp(self):
        self.a = person("a", "sales_executive")
        self.b = person("b", "sales_executive")
        self.lead_b = lead(self.b, "BLead")
        self.contact_b = contact(self.b, "BContact")

    def test_assigned_scope_hides_other_peoples_records(self):
        c = login(self.a)
        self.assertEqual(c.get(reverse("lead_detail", args=[self.lead_b.pk])).status_code, 404)
        self.assertEqual(c.get(reverse("contact_detail", args=[self.contact_b.pk])).status_code, 404)
        self.assertEqual(c.post(reverse("lead_action", args=[self.lead_b.pk]), {"action": "status", "status": "approved"}).status_code, 404)
        self.assertEqual(c.get(reverse("lead_edit", args=[self.lead_b.pk])).status_code, 404)

    def test_view_all_without_edit_is_read_only(self):
        for key in ("viewer", "team_leader"):
            c = login(person(f"r-{key}", key))
            self.assertEqual(c.get(reverse("lead_detail", args=[self.lead_b.pk])).status_code, 200, key)
            self.assertEqual(c.get(reverse("contact_detail", args=[self.contact_b.pk])).status_code, 200, key)
            self.assertEqual(c.post(reverse("lead_action", args=[self.lead_b.pk]), {"action": "status", "status": "approved"}).status_code, 403, key)
            self.assertEqual(c.get(reverse("lead_edit", args=[self.lead_b.pk])).status_code, 403, key)
            self.assertEqual(c.get(reverse("contact_edit", args=[self.contact_b.pk])).status_code, 403, key)
        self.assertEqual(Lead.objects.get(pk=self.lead_b.pk).status, self.lead_b.status)

    def test_edit_any_allows_editing_others_records(self):
        mgr = login(person("m", "manager"))
        self.assertEqual(mgr.get(reverse("lead_edit", args=[self.lead_b.pk])).status_code, 200)
        self.assertEqual(mgr.get(reverse("contact_edit", args=[self.contact_b.pk])).status_code, 200)

    def test_viewer_sees_all_lists_but_nothing_is_editable(self):
        v = person("v", "viewer")
        self.assertEqual(access_count(v, "lead"), 1)
        self.assertEqual(access_count(v, "contact"), 1)
        self.assertEqual(login(v).get(reverse("lead_create")).status_code, 403)
        self.assertEqual(login(v).get(reverse("contact_create")).status_code, 403)

    def test_transfer_needs_assign_and_ownership(self):
        tl = person("tl", "team_leader")
        own = lead(tl, "TLOwn")
        c = login(tl)
        r = c.post(reverse("lead_action", args=[own.pk]), {"action": "transfer", "to_user": self.a.pk, "reason": "x"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Lead.objects.get(pk=own.pk).assigned_to_id, self.a.pk)
        # a lead they can SEE but do not own can't be transferred (no 'edit any')
        r = c.post(reverse("lead_action", args=[self.lead_b.pk]), {"action": "transfer", "to_user": self.a.pk, "reason": "x"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(Lead.objects.get(pk=self.lead_b.pk).assigned_to_id, self.b.pk)

    def test_telecaller_cannot_delete_or_create(self):
        tc = person("tc", "telecaller")
        mine = lead(tc, "TC", reference_by=tc)
        c = login(tc)
        self.assertEqual(c.get(reverse("lead_delete", args=[mine.pk])).status_code, 403)
        self.assertEqual(c.get(reverse("lead_create")).status_code, 403)
        self.assertEqual(c.get(reverse("contact_create")).status_code, 403)
        self.assertEqual(c.get(reverse("lead_detail", args=[mine.pk])).status_code, 200)

    def test_follow_up_completion_needs_its_own_permission(self):
        ct = contact(self.a, "Due", days=-1)
        v = person("v", "viewer")
        self.assertEqual(login(v).post(reverse("followup_complete", args=["contact", ct.pk])).status_code, 403)
        self.assertEqual(login(self.a).post(reverse("followup_complete", args=["contact", ct.pk])).status_code, 302)
        self.assertEqual(Contact.objects.get(pk=ct.pk).followup_status, "done")
        # the detail-page action is guarded by the same permission
        role = custom_role("NoDone", ["contacts_view", "contacts_edit", "followups_view"])
        ct2 = contact(person("nd", role), "Due2", days=-1)
        r = login(User.objects.get(username="nd")).post(reverse("contact_action", args=[ct2.pk]), {"action": "followup_done"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(Contact.objects.get(pk=ct2.pk).followup_status, "pending")

    def test_calling_scope_all_versus_own(self):
        tc = login(person("tc", "telecaller"))
        tl = login(person("tl", "team_leader"))
        self.assertFalse(tc.get(reverse("calling_dashboard")).context["is_admin_view"])
        self.assertEqual(tl.get(reverse("calling_dashboard")).status_code, 200)

    def test_staff_and_attendance_permissions_are_separate(self):
        mgr = login(person("m", "manager"))  # has staff_view + attendance_view_all only
        self.assertEqual(mgr.get(reverse("staff_list")).status_code, 200)
        self.assertEqual(mgr.get(reverse("staff_attendance")).status_code, 200)
        self.assertEqual(mgr.get(reverse("staff_add")).status_code, 403)
        self.assertEqual(mgr.get(reverse("staff_attendance_export")).status_code, 403)
        self.assertEqual(mgr.get(reverse("attendance_devices")).status_code, 403)
        self.assertEqual(mgr.get(reverse("audit_log")).status_code, 403)
        self.assertEqual(mgr.get(reverse("performance")).status_code, 200)  # analytics_view


def access_count(user, kind):
    from . import access
    return (access.visible_leads(user) if kind == "lead" else access.visible_contacts(user)).count()


@FAST
class LegacyAccountRegressionTests(TestCase):
    """Accounts created before roles existed (no crm_role) keep exactly what they could do."""

    def setUp(self):
        self.old_admin = mk("oldadmin", StaffProfile.ROLE_ADMIN)
        self.old_staff = mk("oldstaff")
        StaffProfile.objects.filter(user__in=[self.old_admin, self.old_staff]).update(crm_role=None)
        self.old_admin, self.old_staff = fresh(self.old_admin), fresh(self.old_staff)

    def test_legacy_admin_has_every_permission(self):
        self.assertEqual(rbac.effective_codenames(self.old_admin), catalog.ALL_CODES)
        self.assertEqual(rbac.display_role(self.old_admin), "Admin")
        c = login(self.old_admin)
        for name in ("staff_list", "import_list", "audit_log", "performance", "calling_devices", "holiday_list", "role_list", "all_leads"):
            self.assertEqual(c.get(reverse(name)).status_code, 200, name)

    def test_legacy_staff_keeps_staff_abilities_and_nothing_more(self):
        self.assertEqual(rbac.effective_codenames(self.old_staff), frozenset(catalog.DEFAULT_ROLES["sales_executive"]["perms"]))
        self.assertEqual(rbac.display_role(self.old_staff), "Sales Executive")
        c = login(self.old_staff)
        self.assertEqual(c.get(reverse("my_leads")).status_code, 200)
        self.assertEqual(c.get(reverse("staff_list")).status_code, 403)

    def test_legacy_staff_still_works_when_the_role_table_is_empty(self):
        StaffProfile.objects.update(crm_role=None)
        Role.objects.all().delete()
        u = fresh(self.old_staff)
        self.assertEqual(rbac.effective_codenames(u), frozenset(catalog.DEFAULT_ROLES["sales_executive"]["perms"]))
        self.assertEqual(login(u).get(reverse("my_leads")).status_code, 200)

    def test_existing_login_session_survives_a_role_assignment(self):
        c = login(self.old_staff)
        self.assertEqual(c.get(reverse("my_leads")).status_code, 200)
        rbac.apply_role(self.old_staff, Role.objects.get(key="manager"))
        self.assertEqual(c.get(reverse("my_leads")).status_code, 200)  # no re-login needed
        self.assertEqual(c.get(reverse("all_leads")).status_code, 200)

    def test_existing_assignments_and_passwords_are_untouched_by_role_changes(self):
        lead_obj = lead(self.old_staff, "Keep")
        pw = User.objects.get(pk=self.old_staff.pk).password
        rbac.apply_role(self.old_staff, Role.objects.get(key="viewer"))
        self.assertEqual(Lead.objects.get(pk=lead_obj.pk).assigned_to_id, self.old_staff.pk)
        self.assertEqual(User.objects.get(pk=self.old_staff.pk).password, pw)

    def test_old_role_flag_stays_in_step_with_the_new_role(self):
        for key, flag in (("admin", "admin"), ("manager", "staff"), ("viewer", "staff"), ("sales_executive", "staff")):
            rbac.apply_role(self.old_staff, Role.objects.get(key=key))
            self.assertEqual(StaffProfile.objects.get(user=self.old_staff).role, flag, key)

    def test_catalogue_is_consistent(self):
        self.assertEqual(len(catalog.BY_CODE), len(catalog.CATALOG))
        for p in catalog.CATALOG:
            self.assertIn(p.module, catalog.MODULE_LABELS)
            self.assertIn(p.action, catalog.ACTION_LABELS)
            self.assertLessEqual(len(p.code), 100)
