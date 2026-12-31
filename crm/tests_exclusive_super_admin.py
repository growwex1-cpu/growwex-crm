"""
Run:  python manage.py test crm.tests_exclusive_super_admin --settings=kota_money.settings_test

Exactly ONE Super Admin: the existing owner. Nobody else can be created as / promoted to / added to Super Admin through the dropdowns,
forged POSTs, role APIs, the model layer, the Django admin or the management commands, and the owner cannot be demoted, un-staffed or
deleted through the app. The legacy suites run with the guard off (settings_test); every test here switches it on.
"""
import io
import os
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from . import permissions as catalog, rbac, super_admin_guard as guard
from .models import AuditLog, Role, StaffProfile
from .tests_roles_permissions import custom_role, fresh, login, mk, person, staff_post, superuser

User = get_user_model()
NEW_STAFF = {"full_name": "New Person", "email": "new.person@example.com", "phone": "", "password": "Str0ng-pass-99!", "status": "active"}


@override_settings(EXCLUSIVE_SUPER_ADMIN=True, ATTENDANCE_ENFORCED=False)
class ExclusiveSuperAdmin(TestCase):
    def setUp(self):
        self.owner = superuser("owner")                         # the first (and only) Super Admin: allowed because none exists yet
        self.admin = mk("boss", StaffProfile.ROLE_ADMIN)
        self.staff = person("emp", "sales_executive")
        self.super_role = Role.objects.get(key=catalog.SUPER_ADMIN)

    def only_the_owner_is_super_admin(self):
        self.assertEqual(list(User.objects.filter(is_superuser=True)), [self.owner])
        self.assertEqual(list(StaffProfile.objects.filter(crm_role=self.super_role).values_list("user_id", flat=True)), [self.owner.pk])

    # ---------------------------------------------------------------- 1. the dropdowns
    def test_super_admin_is_absent_from_the_add_staff_dropdown_for_everyone(self):
        for actor in (self.owner, self.admin):
            html = login(actor).get(reverse("staff_add")).content.decode()
            self.assertNotIn('value="super_admin"', html)
            self.assertNotIn(">Super Admin<", html)
            for name in ("Manager", "Telecaller", "Sales Executive"):
                self.assertIn(name, html)                       # the operational roles are all still there

    def test_super_admin_is_absent_from_the_edit_staff_dropdown(self):
        for actor in (self.owner, self.admin):
            html = login(actor).get(reverse("staff_edit", args=[self.staff.pk])).content.decode()
            self.assertNotIn('value="super_admin"', html)

    def test_assignable_roles_never_include_super_admin(self):
        for actor in (self.owner, self.admin):
            self.assertNotIn(catalog.SUPER_ADMIN, [r.key for r in rbac.assignable_roles(actor)])
            self.assertFalse(rbac.can_assign_role(actor, self.super_role))

    # ---------------------------------------------------------------- 2. normal staff creation still works
    def test_normal_staff_can_still_be_created_by_the_owner_and_by_an_admin(self):
        for actor, email in ((self.owner, "a1@example.com"), (self.admin, "a2@example.com")):
            r = login(actor).post(reverse("staff_add"), {**NEW_STAFF, "email": email, "role": "telecaller"})
            self.assertEqual(r.status_code, 302)
            created = User.objects.get(email=email)
            self.assertEqual(created.staff_profile.crm_role.key, "telecaller")
            self.assertFalse(created.is_superuser)
            self.assertFalse(created.is_staff)

    def test_custom_roles_are_still_offered_and_assignable(self):
        role = custom_role("Collections", ["leads_view"])
        c = login(self.admin)
        self.assertIn("Collections", c.get(reverse("staff_add")).content.decode())
        c.post(reverse("staff_edit", args=[self.staff.pk]), staff_post(self.staff, role.key))
        self.assertEqual(fresh(self.staff).staff_profile.crm_role, role)
        self.assertEqual(rbac.effective_codenames(fresh(self.staff)), frozenset(["leads_view"]))   # existing custom-role permissions unchanged

    # ---------------------------------------------------------------- 3. forged requests
    def test_forged_post_cannot_create_a_super_admin(self):
        for actor in (self.owner, self.admin):
            r = login(actor).post(reverse("staff_add"), {**NEW_STAFF, "email": "forged@example.com", "role": "super_admin"})
            self.assertEqual(r.status_code, 403)
            self.assertFalse(User.objects.filter(email="forged@example.com").exists())
        self.assertTrue(AuditLog.objects.filter(action="super_admin_grant_denied").exists())
        self.only_the_owner_is_super_admin()

    def test_forged_post_cannot_promote_an_existing_staff_member(self):
        for actor in (self.owner, self.admin):
            r = login(actor).post(reverse("staff_edit", args=[self.staff.pk]), staff_post(self.staff, "super_admin"))
            self.assertEqual(r.status_code, 403)
        staff = fresh(self.staff)
        self.assertFalse(staff.is_superuser)
        self.assertEqual(staff.staff_profile.crm_role.key, "sales_executive")
        self.only_the_owner_is_super_admin()

    def test_forged_post_with_a_role_id_or_odd_casing_is_still_refused(self):
        for value in ("SUPER_ADMIN", " super_admin ", str(self.super_role.pk)):
            r = login(self.admin).post(reverse("staff_edit", args=[self.staff.pk]), staff_post(self.staff, value))
            self.assertIn(r.status_code, (200, 403))           # 403 for the exact key, a form error for anything else: never a promotion
            self.assertFalse(fresh(self.staff).is_superuser)
            self.assertNotEqual(fresh(self.staff).staff_profile.crm_role_id, self.super_role.pk)

    # ---------------------------------------------------------------- 4/5. self-promotion and unauthorized admins
    def test_staff_cannot_promote_themselves(self):
        c = login(self.staff)
        r = c.post(reverse("staff_edit", args=[self.staff.pk]), staff_post(self.staff, "super_admin"))
        self.assertIn(r.status_code, (302, 403))
        staff = fresh(self.staff)
        self.assertFalse(staff.is_superuser)
        with self.assertRaises(guard.SuperAdminProtected):
            staff.is_superuser = True
            staff.save()
        with self.assertRaises(guard.SuperAdminProtected):
            staff = fresh(self.staff)
            staff.is_staff = True
            staff.save()

    def test_an_admin_cannot_grant_super_admin_through_service_or_model_calls(self):
        with self.assertRaises(guard.SuperAdminProtected):
            rbac.apply_role(self.staff, self.super_role)
        profile = self.staff.staff_profile
        profile.crm_role = self.super_role
        with self.assertRaises(guard.SuperAdminProtected):
            profile.save()
        # Django runs m2m add() and delete() in atomic(savepoint=False): a refusal raised inside marks the surrounding test
        # transaction as broken, so each deliberately blocked call gets its own savepoint (the guard itself is unchanged).
        with self.assertRaises(guard.SuperAdminProtected), transaction.atomic():
            self.staff.groups.add(self.super_role.group)
        with self.assertRaises(guard.SuperAdminProtected), transaction.atomic():
            self.super_role.group.user_set.add(self.staff)
        self.only_the_owner_is_super_admin()

    def test_a_second_super_admin_or_django_admin_user_cannot_be_created(self):
        with self.assertRaises(guard.SuperAdminProtected):
            User.objects.create_superuser("second", "second@example.com", "pw")
        with self.assertRaises(guard.SuperAdminProtected):
            User.objects.create_user("sneaky", password="pw", is_staff=True)
        self.only_the_owner_is_super_admin()

    def test_no_look_alike_super_admin_role_can_be_created(self):
        c = login(self.admin)
        before = Role.objects.filter(name__iexact="Super Admin").count()
        c.post(reverse("role_create"), {"name": "Super Admin", "description": "x", "is_active": "on", "perm": ["leads_view"], "step": "save"})
        c.post(reverse("role_create"), {"name": "SUPERADMIN", "description": "x", "is_active": "on", "perm": ["leads_view"], "step": "save"})
        self.assertEqual(Role.objects.filter(name__iexact="Super Admin").count(), before)

    # ---------------------------------------------------------------- 6. the owner keeps everything
    def test_the_owner_retains_full_access(self):
        c = login(self.owner)
        for name in ("staff_list", "role_list", "settings_page", "staff_add"):
            self.assertEqual(c.get(reverse(name)).status_code, 200, name)
        self.assertEqual(c.get(reverse("staff_detail", args=[self.staff.pk])).status_code, 200)
        self.assertEqual(c.get(reverse("staff_credentials", args=[self.staff.pk])).status_code, 200)
        self.assertTrue(self.owner.is_superuser and self.owner.is_staff)
        self.assertEqual(self.owner.staff_profile.crm_role.key, catalog.SUPER_ADMIN)

    def test_the_owner_can_still_manage_ordinary_staff(self):
        r = login(self.owner).post(reverse("staff_edit", args=[self.staff.pk]), staff_post(self.staff, "telecaller"))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(fresh(self.staff).staff_profile.crm_role.key, "telecaller")

    # ---------------------------------------------------------------- 3 (owner protection)
    def test_the_owner_cannot_demote_themselves_through_the_staff_screens(self):
        c = login(self.owner)
        c.post(reverse("staff_edit", args=[self.owner.pk]), staff_post(self.owner, "admin"))
        owner = fresh(self.owner)
        self.assertTrue(owner.is_superuser)
        self.assertEqual(owner.staff_profile.crm_role.key, catalog.SUPER_ADMIN)
        from .forms import StaffEditForm

        form = StaffEditForm(instance=self.owner, actor=self.owner)
        self.assertTrue(form.fields["role"].disabled)                        # shown, never editable
        self.assertEqual([k for k, _ in form.fields["role"].choices], [catalog.SUPER_ADMIN])

    def test_the_owner_cannot_be_demoted_unstaffed_or_deleted_through_the_application(self):
        with self.assertRaises(guard.SuperAdminProtected):
            rbac.apply_role(self.owner, Role.objects.get(key="admin"))
        owner = fresh(self.owner)
        owner.is_superuser = False
        with self.assertRaises(guard.SuperAdminProtected):
            owner.save()
        owner = fresh(self.owner)
        owner.is_staff = False
        with self.assertRaises(guard.SuperAdminProtected):
            owner.save()
        with self.assertRaises(guard.SuperAdminProtected), transaction.atomic():
            fresh(self.owner).delete()
        self.assertTrue(fresh(self.owner).is_superuser)

    def test_an_admin_cannot_touch_the_owner_account(self):
        c = login(self.admin)
        self.assertIn(c.get(reverse("staff_edit", args=[self.owner.pk])).status_code, (403, 404, 302))
        self.assertIn(c.post(reverse("staff_credentials", args=[self.owner.pk]),
                             {"action": "save_identity", "username": "owner", "email": "hijack@example.com"}).status_code, (302, 403, 404))
        self.assertNotEqual(fresh(self.owner).email, "hijack@example.com")

    def test_saving_the_owner_with_unchanged_flags_still_works(self):
        owner = fresh(self.owner)
        owner.first_name = "Owner"
        owner.save()                              # ordinary edits to the owner's profile are not blocked
        owner.save(update_fields=["last_login"])
        self.assertEqual(fresh(self.owner).first_name, "Owner")

    # ---------------------------------------------------------------- 8. only the designated owner
    def test_only_the_designated_owner_retains_super_admin_after_every_attempt(self):
        c = login(self.admin)
        c.post(reverse("staff_add"), {**NEW_STAFF, "role": "super_admin"})
        c.post(reverse("staff_edit", args=[self.staff.pk]), staff_post(self.staff, "super_admin"))
        login(self.staff).post(reverse("staff_edit", args=[self.staff.pk]), staff_post(self.staff, "super_admin"))
        self.only_the_owner_is_super_admin()
        self.assertFalse(User.objects.filter(is_staff=True).exclude(pk=self.owner.pk).exists())

    # ---------------------------------------------------------------- bootstrap / recovery and existing installs
    def test_appointment_is_possible_only_when_nobody_is_an_active_super_admin(self):
        self.assertFalse(guard.may_appoint_super_admin())
        with guard.allow_super_admin_change():
            self.assertTrue(guard.may_appoint_super_admin())
            User.objects.filter(pk=self.owner.pk).update(is_active=False)     # simulate a lock-out
        self.assertTrue(guard.may_appoint_super_admin())

    def test_promote_command_refuses_while_a_super_admin_is_active(self):
        with self.assertRaises(CommandError):
            call_command("promote_super_admin", "emp", "--confirm", stdout=io.StringIO())
        self.assertFalse(fresh(self.staff).is_superuser)

    def test_promote_command_works_for_recovery_when_none_is_active(self):
        with guard.allow_super_admin_change():
            User.objects.filter(pk=self.owner.pk).update(is_active=False)
        call_command("promote_super_admin", "emp", "--confirm", stdout=io.StringIO())
        self.assertTrue(fresh(self.staff).is_superuser)

    def test_initial_superuser_env_with_another_username_creates_nothing(self):
        env = {"DJANGO_SUPERUSER_USERNAME": "intruder", "DJANGO_SUPERUSER_PASSWORD": "Whatever-123!", "DJANGO_SUPERUSER_EMAIL": "i@example.com"}
        with mock.patch.dict(os.environ, env):
            call_command("create_initial_superuser", stdout=io.StringIO())
        self.assertFalse(User.objects.filter(username="intruder").exists())
        self.only_the_owner_is_super_admin()

    def test_an_install_that_already_has_several_superusers_is_not_downgraded(self):
        with guard.allow_super_admin_change():
            legacy = User.objects.create_superuser("legacy2", "legacy2@example.com", "pw")
        legacy.first_name = "Legacy"
        legacy.save()                             # unchanged flags: allowed
        out = io.StringIO()
        call_command("show_super_admins", stdout=out)
        text = out.getvalue()
        self.assertIn("owner", text)
        self.assertIn("legacy2", text)
        self.assertIn("2 active Super Admins", text)
        self.assertTrue(fresh(legacy).is_superuser)                   # nothing was changed
        with self.assertRaises(guard.SuperAdminProtected):            # but no THIRD one can be created
            User.objects.create_superuser("third", "t@example.com", "pw")

    def test_show_super_admins_prints_no_secrets(self):
        out = io.StringIO()
        call_command("show_super_admins", stdout=out)
        self.assertIn("Exactly one active Super Admin.", out.getvalue())
        for private in ("pw", "@x.com", "password"):
            self.assertNotIn(private, out.getvalue())

    def test_django_admin_user_form_cannot_be_used_to_escalate(self):
        from tenancy.models import PlatformOwner

        owner_client = login(self.owner)
        # Phase 2: is_superuser/is_staff alone no longer opens the Django admin; an active PlatformOwner row is required.
        self.assertNotEqual(owner_client.get("/admin/").status_code, 200)
        PlatformOwner.objects.create(user=self.owner)
        self.assertEqual(owner_client.get("/admin/").status_code, 200)
        self.assertNotEqual(login(self.admin).get("/admin/").status_code, 200)     # ordinary admins are not Django staff
        staff = fresh(self.staff)
        staff.is_superuser = True
        with self.assertRaises(guard.SuperAdminProtected):
            staff.save()                                                           # the guard also covers admin-site saves


class GuardIsOffForLegacySuites(TestCase):
    """The legacy suites (and a deliberate EXCLUSIVE_SUPER_ADMIN=0) keep the old behaviour."""

    def test_default_test_settings_leave_the_guard_off(self):
        self.assertFalse(guard.exclusive_enabled())
        User.objects.create_superuser("a", "a@x.com", "pw")
        User.objects.create_superuser("b", "b@x.com", "pw")           # allowed when the guard is off

    def test_the_production_default_is_on(self):
        import pathlib

        from django.conf import settings

        source = pathlib.Path(settings.BASE_DIR, "kota_money", "settings.py").read_text(encoding="utf-8")
        self.assertIn('EXCLUSIVE_SUPER_ADMIN = os.environ.get("EXCLUSIVE_SUPER_ADMIN", "1")', source)
