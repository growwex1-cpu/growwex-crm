"""
Run:  python manage.py test crm.tests_security_phase1

Phase 1 security fixes: safe login redirects, POST-only staff status toggle, self-deactivation and
last-administrator protection, password validation on admin-created staff, deactivated-admin access,
email/username synchronisation, and constant-time n8n API key comparison.
"""
from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from . import services
from .models import StaffProfile

User = get_user_model()
FAST = override_settings(
    ATTENDANCE_ENFORCED=False,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],  # speed only; hashing is not under test
)
PW = "Zq7!mPx92vLk"


def mk(email, role=StaffProfile.ROLE_STAFF, status=StaffProfile.STATUS_ACTIVE, name=None):
    u = User.objects.create_user(username=email, email=email, password=PW, first_name=name or email.split("@")[0])
    p = u.staff_profile
    p.role, p.status = role, status
    p.save()
    return u


def login(user):
    c = Client()
    c.force_login(user)
    return c


@FAST
class LoginRedirectTests(TestCase):
    def setUp(self):
        mk("staff@x.com")

    def _post(self, nxt):
        data = {"username": "staff@x.com", "password": PW}
        if nxt is not None:
            data["next"] = nxt
        return Client().post(reverse("login"), data)

    def test_internal_next_is_honoured(self):
        r = self._post("/leads/follow-ups/")
        self.assertEqual((r.status_code, r["Location"]), (302, "/leads/follow-ups/"))

    def test_internal_next_via_query_string_is_honoured(self):
        r = Client().post(reverse("login") + "?next=/contacts/", {"username": "staff@x.com", "password": PW})
        self.assertEqual(r["Location"], "/contacts/")

    def test_external_and_dangerous_next_fall_back_to_dashboard(self):
        for bad in ("https://evil.example/phish", "http://evil.example", "//evil.example/x",
                    "///evil.example", "javascript:alert(1)", "https:evil.example", "\\\\evil.example"):
            with self.subTest(next=bad):
                r = self._post(bad)
                self.assertEqual(r.status_code, 302)
                self.assertEqual(r["Location"], reverse("dashboard"))

    def test_missing_next_goes_to_dashboard(self):
        self.assertEqual(self._post(None)["Location"], reverse("dashboard"))


@FAST
class StaffStatusToggleTests(TestCase):
    def setUp(self):
        self.admin = mk("admin@x.com", StaffProfile.ROLE_ADMIN)
        self.other_admin = mk("admin2@x.com", StaffProfile.ROLE_ADMIN)
        self.staff = mk("staff@x.com")
        self.url = reverse("staff_toggle_status", args=[self.staff.pk])

    def status(self, u):
        return StaffProfile.objects.get(user=u).status

    def test_get_never_changes_status(self):
        r = login(self.admin).get(self.url)
        self.assertEqual(r.status_code, 405)
        self.assertEqual(self.status(self.staff), StaffProfile.STATUS_ACTIVE)

    def test_post_toggles_both_ways(self):
        c = login(self.admin)
        c.post(self.url)
        self.assertEqual(self.status(self.staff), StaffProfile.STATUS_INACTIVE)
        c.post(self.url)
        self.assertEqual(self.status(self.staff), StaffProfile.STATUS_ACTIVE)

    def test_staff_user_cannot_toggle(self):
        r = login(self.staff).post(reverse("staff_toggle_status", args=[self.admin.pk]))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.status(self.admin), StaffProfile.STATUS_ACTIVE)

    def test_anonymous_is_sent_to_login_and_nothing_changes(self):
        r = Client().post(self.url)
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])
        self.assertEqual(self.status(self.staff), StaffProfile.STATUS_ACTIVE)

    def test_admin_cannot_deactivate_self(self):
        login(self.admin).post(reverse("staff_toggle_status", args=[self.admin.pk]))
        self.assertEqual(self.status(self.admin), StaffProfile.STATUS_ACTIVE)

    def test_delete_and_remove_endpoints_do_not_act_on_get(self):
        c = login(self.admin)
        c.get(reverse("staff_delete", args=[self.staff.pk]))
        self.assertTrue(User.objects.filter(pk=self.staff.pk).exists())
        c.get(reverse("staff_remove", args=[self.staff.pk]))  # confirmation page only
        self.assertEqual(self.status(self.staff), StaffProfile.STATUS_ACTIVE)

    def test_staff_cannot_use_remove_or_delete(self):
        c = login(self.staff)
        self.assertEqual(c.post(reverse("staff_delete", args=[self.other_admin.pk])).status_code, 403)
        self.assertEqual(c.post(reverse("staff_remove", args=[self.other_admin.pk]), {"choice": "keep_inactive"}).status_code, 403)


@FAST
class SelfAndLastAdminProtectionTests(TestCase):
    def setUp(self):
        self.admin = mk("admin@x.com", StaffProfile.ROLE_ADMIN)
        self.other = mk("admin2@x.com", StaffProfile.ROLE_ADMIN)

    def edit(self, actor, target, **over):
        data = {"full_name": target.first_name, "email": target.email, "phone": "",
                "role": target.staff_profile.role, "status": target.staff_profile.status}
        data.update(over)
        return login(actor).post(reverse("staff_edit", args=[target.pk]), data)

    def profile(self, u):
        return StaffProfile.objects.get(user=u)

    def test_admin_cannot_deactivate_self_through_edit_form(self):
        self.edit(self.admin, self.admin, status=StaffProfile.STATUS_INACTIVE)
        self.assertEqual(self.profile(self.admin).status, StaffProfile.STATUS_ACTIVE)

    def test_admin_cannot_demote_self(self):
        self.edit(self.admin, self.admin, role=StaffProfile.ROLE_STAFF)
        self.assertEqual(self.profile(self.admin).role, StaffProfile.ROLE_ADMIN)

    def test_admin_can_demote_another_admin_while_one_remains(self):
        r = self.edit(self.admin, self.other, role=StaffProfile.ROLE_STAFF)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.profile(self.other).role, StaffProfile.ROLE_STAFF)

    def test_guard_refuses_to_remove_the_last_active_admin(self):
        StaffProfile.objects.filter(user=self.other).update(status=StaffProfile.STATUS_INACTIVE)  # only self.admin is active now
        for kwargs in ({"new_status": StaffProfile.STATUS_INACTIVE}, {"new_role": StaffProfile.ROLE_STAFF},
                       {"new_role": StaffProfile.ROLE_STAFF, "new_status": StaffProfile.STATUS_INACTIVE}):
            with self.subTest(**kwargs), self.assertRaises(services.LastAdminError):
                services.assert_not_last_active_admin(self.admin, **kwargs)

    def test_guard_allows_changes_when_another_active_admin_exists_or_target_not_an_admin(self):
        services.assert_not_last_active_admin(self.admin, new_status=StaffProfile.STATUS_INACTIVE)  # `other` remains
        staff = mk("s@x.com")
        services.assert_not_last_active_admin(staff, new_status=StaffProfile.STATUS_INACTIVE)
        StaffProfile.objects.filter(user=self.other).update(status=StaffProfile.STATUS_INACTIVE)
        services.assert_not_last_active_admin(self.other, new_status=StaffProfile.STATUS_INACTIVE)  # already inactive

    def test_demoting_one_of_two_admins_then_the_other_cannot_strip_the_last(self):
        self.edit(self.admin, self.other, role=StaffProfile.ROLE_STAFF)  # one admin left
        with self.assertRaises(services.LastAdminError):
            services.assert_not_last_active_admin(self.admin, new_role=StaffProfile.ROLE_STAFF)


@FAST
class StaffCreatePasswordValidationTests(TestCase):
    def setUp(self):
        self.admin = mk("admin@x.com", StaffProfile.ROLE_ADMIN)

    def create(self, **over):
        data = {"full_name": "New Person", "email": "new@x.com", "phone": "", "password": PW,
                "role": "staff", "status": "active"}
        data.update(over)
        return login(self.admin).post(reverse("staff_add"), data)

    def test_weak_passwords_are_rejected(self):
        for weak in ("1", "12345678", "password", "short1!", "new@x.com"):
            with self.subTest(password=weak):
                r = self.create(password=weak)
                self.assertEqual(r.status_code, 200)
                self.assertFalse(User.objects.filter(username="new@x.com").exists())

    def test_strong_password_creates_the_account_and_it_can_log_in(self):
        r = self.create()
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Client().login(username="new@x.com", password=PW))

    def test_email_clashing_with_an_existing_username_is_rejected(self):
        User.objects.create_user("taken@x.com", email="other@x.com", password=PW)
        r = self.create(email="taken@x.com")
        self.assertEqual(r.status_code, 200)


@FAST
class EmailUsernameSyncTests(TestCase):
    def setUp(self):
        self.admin = mk("admin@x.com", StaffProfile.ROLE_ADMIN)
        self.staff = mk("staff@x.com")

    def edit_email(self, target, new_email, actor=None):
        data = {"full_name": "Staff", "email": new_email, "phone": "",
                "role": target.staff_profile.role, "status": target.staff_profile.status}
        return login(actor or self.admin).post(reverse("staff_edit", args=[target.pk]), data)

    def test_changed_email_becomes_the_login_and_old_login_stops_working(self):
        r = self.edit_email(self.staff, "renamed@x.com")
        self.assertEqual(r.status_code, 302)
        u = User.objects.get(pk=self.staff.pk)
        self.assertEqual((u.email, u.username), ("renamed@x.com", "renamed@x.com"))
        self.assertTrue(Client().login(username="renamed@x.com", password=PW))
        self.assertFalse(Client().login(username="staff@x.com", password=PW))

    def test_other_account_data_and_pk_are_preserved(self):
        pk = self.staff.pk
        self.edit_email(self.staff, "renamed@x.com")
        u = User.objects.get(pk=pk)
        self.assertEqual(u.pk, pk)
        self.assertEqual(StaffProfile.objects.get(user=u).role, StaffProfile.ROLE_STAFF)

    def test_collisions_are_rejected_on_email_and_on_username(self):
        User.objects.create_user("legacy-login", email="legacy@x.com", password=PW)
        User.objects.create_user("clash@x.com", email="different@x.com", password=PW)  # username == the new email
        for clash in ("admin@x.com", "ADMIN@x.com", "legacy@x.com", "clash@x.com"):
            with self.subTest(email=clash):
                r = self.edit_email(self.staff, clash)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(User.objects.get(pk=self.staff.pk).username, "staff@x.com")

    def test_username_that_is_not_the_old_email_is_left_alone(self):
        u = User.objects.create_user("boss", email="boss@x.com", password=PW)
        p = u.staff_profile
        p.role = StaffProfile.ROLE_STAFF
        p.save()
        self.edit_email(u, "boss2@x.com")
        u.refresh_from_db()
        self.assertEqual((u.username, u.email), ("boss", "boss2@x.com"))

    def test_self_service_profile_email_change_keeps_login_in_sync_and_blocks_duplicates(self):
        c = login(self.staff)
        r = c.post(reverse("profile"), {"full_name": "Staff", "email": "admin@x.com", "phone": ""})
        self.assertEqual(User.objects.get(pk=self.staff.pk).email, "staff@x.com")  # duplicate refused
        c.post(reverse("profile"), {"full_name": "Staff", "email": "me@x.com", "phone": ""})
        u = User.objects.get(pk=self.staff.pk)
        self.assertEqual((u.email, u.username), ("me@x.com", "me@x.com"))


@FAST
class DeactivatedAccountAccessTests(TestCase):
    def test_deactivated_admin_with_a_live_session_is_logged_out_of_admin_views(self):
        admin = mk("admin@x.com", StaffProfile.ROLE_ADMIN)
        mk("admin2@x.com", StaffProfile.ROLE_ADMIN)
        c = login(admin)
        self.assertEqual(c.get(reverse("staff_list")).status_code, 200)
        StaffProfile.objects.filter(user=admin).update(status=StaffProfile.STATUS_INACTIVE)
        r = c.get(reverse("staff_list"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login/", r["Location"])
        self.assertEqual(c.get(reverse("staff_list")).status_code, 302)  # session was ended, not just redirected once

    def test_deactivated_admin_cannot_post_to_admin_actions(self):
        admin = mk("admin@x.com", StaffProfile.ROLE_ADMIN)
        victim = mk("v@x.com")
        c = login(admin)
        StaffProfile.objects.filter(user=admin).update(status=StaffProfile.STATUS_INACTIVE)
        c.post(reverse("staff_toggle_status", args=[victim.pk]))
        self.assertEqual(StaffProfile.objects.get(user=victim).status, StaffProfile.STATUS_ACTIVE)

    def test_deactivated_staff_is_logged_out_of_normal_views_and_active_staff_still_gets_in(self):
        staff = mk("s@x.com")
        c = login(staff)
        self.assertEqual(c.get(reverse("dashboard")).status_code, 200)
        StaffProfile.objects.filter(user=staff).update(status=StaffProfile.STATUS_INACTIVE)
        self.assertEqual(c.get(reverse("dashboard")).status_code, 302)

    def test_active_staff_still_gets_403_not_a_logout_on_admin_pages(self):
        c = login(mk("s@x.com"))
        self.assertEqual(c.get(reverse("staff_list")).status_code, 403)
        self.assertEqual(c.get(reverse("dashboard")).status_code, 200)


@override_settings(N8N_API_KEY="unit-test-key-123")
class ApiKeyComparisonTests(TestCase):      # a key now resolves to an organisation, which needs the database
    def call(self, **headers):
        return Client().post(reverse("api_lead_create"), data="{}", content_type="application/json", **headers)

    def test_correct_key_passes_authentication(self):
        self.assertEqual(self.call(HTTP_X_N8N_API_KEY="unit-test-key-123").status_code, 400)  # authenticated; payload invalid

    def test_wrong_missing_prefix_and_extended_keys_are_unauthorised(self):
        for bad in ({}, {"HTTP_X_N8N_API_KEY": ""}, {"HTTP_X_N8N_API_KEY": "wrong"},
                    {"HTTP_X_N8N_API_KEY": "unit-test-key-12"}, {"HTTP_X_N8N_API_KEY": "unit-test-key-1234"}):
            with self.subTest(headers=bad):
                self.assertEqual(self.call(**bad).status_code, 401)

    def test_non_ascii_header_is_rejected_cleanly_not_a_500(self):
        self.assertEqual(self.call(HTTP_X_N8N_API_KEY="clé-ünï").status_code, 401)

    @override_settings(N8N_API_KEY="")
    def test_unset_server_key_fails_closed_even_with_an_empty_header(self):
        self.assertEqual(self.call(HTTP_X_N8N_API_KEY="").status_code, 401)
        self.assertEqual(self.call().status_code, 401)

    def test_uses_hmac_compare_digest(self):
        import inspect
        from tenancy import apikeys
        self.assertIn("hmac.compare_digest", inspect.getsource(apikeys.org_from_api_key))
