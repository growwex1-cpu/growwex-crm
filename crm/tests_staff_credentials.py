"""
Run:  python manage.py test crm.tests_staff_credentials --settings=kota_money.settings_test

Authorised admins manage staff usernames, verified e-mails and password resets (Staff > Login & e-mail).
"""
import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import AuthToken, AuditLog, Role, StaffProfile

User = get_user_model()


def make_user(username, role=StaffProfile.ROLE_STAFF, email="", verified=False, **kw):
    user = User.objects.create_user(username, email=email, password="Old-Passw0rd!x", **kw)
    profile, _ = StaffProfile.objects.get_or_create(user=user)
    profile.role, profile.email_verified = role, verified
    profile.save()
    return user


@override_settings(ATTENDANCE_ENFORCED=False)
class Base(TestCase):
    def setUp(self):
        self.root = make_user("root", StaffProfile.ROLE_ADMIN, "root@kota.test", True, is_superuser=True, is_staff=True)
        self.admin = make_user("admin2", StaffProfile.ROLE_ADMIN, "admin2@kota.test", True)
        self.staff = make_user("rahul", email="rahul@kota.test", verified=True, first_name="Rahul")
        self.other = make_user("amit", email="amit@kota.test", verified=False)
        self.rc, self.ac, self.sc = Client(), Client(), Client()
        self.rc.force_login(self.root); self.ac.force_login(self.admin); self.sc.force_login(self.staff)
        p = mock.patch("crm.auth_tokens.requests.post", return_value=mock.Mock(status_code=200))
        self.mock_post = p.start(); self.addCleanup(p.stop)
        self.url = reverse("staff_credentials", args=[self.staff.pk])

    def events(self):
        return [json.loads(c.kwargs["data"].decode())["event"] for c in self.mock_post.call_args_list]

    def act(self, action, client=None, follow=False, **data):
        # ``follow`` is a test-client option, not form data (it used to be swallowed into the POST body, so redirects were never followed)
        return (client or self.ac).post(self.url, {"action": action, **data}, follow=follow)


class Access(Base):
    def test_staff_without_the_permission_is_refused(self):
        self.assertEqual(self.sc.get(reverse("staff_credentials", args=[self.other.pk])).status_code, 403)
        self.assertEqual(self.sc.post(reverse("staff_credentials", args=[self.other.pk]), {"action": "send_reset"}).status_code, 403)
        self.assertEqual(self.mock_post.call_count, 0)

    def test_anonymous_redirected_to_login(self):
        self.assertEqual(Client().get(self.url).status_code, 302)

    def test_admin_can_open_page_and_it_shows_masked_email(self):
        r = self.ac.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "r***l@kota.test")          # the actions panel shows the masked address

    def test_non_super_admin_cannot_touch_a_super_admin(self):
        self.assertEqual(self.ac.get(reverse("staff_credentials", args=[self.root.pk])).status_code, 403)
        self.assertEqual(self.rc.get(reverse("staff_credentials", args=[self.admin.pk])).status_code, 200)

    def test_both_new_permissions_exist_in_the_catalogue(self):
        from .permissions import ALL_CODES
        self.assertIn("staff_credentials", ALL_CODES)
        self.assertIn("requirements_manage", ALL_CODES)
        # make_user() changes the profile AFTER create_user() cached the signal-created one on the instance; a real request loads
        # the user fresh, so ask a fresh instance (permission and profile caches live on the instance)
        admin, staff = User.objects.get(pk=self.admin.pk), User.objects.get(pk=self.staff.pk)
        self.assertTrue(admin.has_perm("crm.staff_credentials"))           # admin-level accounts hold every permission
        self.assertFalse(staff.has_perm("crm.staff_credentials"))


class Identity(Base):
    def save(self, **over):
        data = {"username": "rahul", "email": "rahul@kota.test", **over}
        return self.act("save_identity", **data)

    def test_username_change_works_and_old_one_stops_logging_in(self):
        r = self.save(username="rahul.sharma")
        self.assertEqual(r.status_code, 302)
        self.staff.refresh_from_db()
        self.assertEqual(self.staff.username, "rahul.sharma")
        self.assertTrue(Client().login(username="rahul.sharma", password="Old-Passw0rd!x"))
        self.assertFalse(Client().login(username="rahul", password="Old-Passw0rd!x"))
        self.assertTrue(AuditLog.objects.filter(action="staff_username_changed").exists())

    def test_username_rules_and_uniqueness(self):
        self.assertIn("username", self.save(username="has space").context["cred_form"].errors)
        self.assertIn("username", self.save(username="ab").context["cred_form"].errors)
        self.assertIn("username", self.save(username="AMIT").context["cred_form"].errors)           # case-insensitive clash
        self.assertIn("username", self.save(username="amit@kota.test").context["cred_form"].errors)  # clashes with another e-mail
        self.staff.refresh_from_db(); self.assertEqual(self.staff.username, "rahul")

    def test_email_must_be_unique(self):
        self.assertIn("email", self.save(email="AMIT@kota.test").context["cred_form"].errors)

    def test_changed_email_becomes_unverified_unless_admin_confirms(self):
        self.save(email="new@kota.test")
        self.assertFalse(StaffProfile.objects.get(user=self.staff).email_verified)
        self.save(email="newer@kota.test", mark_verified="on")
        profile = StaffProfile.objects.get(user=self.staff)
        self.assertTrue(profile.email_verified); self.assertIsNotNone(profile.email_verified_at)

    def test_unchanged_verified_email_stays_verified_when_only_username_changes(self):
        self.save(username="rahul2")
        self.assertTrue(StaffProfile.objects.get(user=self.staff).email_verified)

    def test_email_change_voids_unused_links_sent_to_the_old_address(self):
        self.act("send_reset")
        self.assertEqual(AuthToken.objects.filter(used_at__isnull=True).count(), 1)
        self.save(email="moved@kota.test")
        self.assertEqual(AuthToken.objects.filter(used_at__isnull=True).count(), 0)

    def test_email_style_username_follows_a_changed_email_like_staff_edit_does(self):
        u = make_user("follow@kota.test", email="follow@kota.test", verified=True)
        self.ac.post(reverse("staff_credentials", args=[u.pk]), {"action": "save_identity", "username": "follow@kota.test", "email": "follow2@kota.test"})
        u.refresh_from_db()
        self.assertEqual((u.username, u.email), ("follow2@kota.test", "follow2@kota.test"))

    def test_email_audit_log_never_stores_full_addresses(self):
        self.save(email="private.person@kota.test")
        entry = AuditLog.objects.filter(action="staff_email_changed").latest("id")
        self.assertNotIn("private.person", json.dumps(entry.details))


class Mail(Base):
    def test_send_reset_to_verified_address(self):
        r = self.act("send_reset")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.events(), ["password_reset"])
        token = AuthToken.objects.get()
        self.assertEqual(token.created_by, self.admin)
        self.assertTrue(AuditLog.objects.filter(action="staff_password_reset_sent").exists())

    def test_send_reset_refused_for_unverified_address(self):
        r = self.ac.post(reverse("staff_credentials", args=[self.other.pk]), {"action": "send_reset"}, follow=True)
        self.assertEqual(self.events(), [])
        self.assertContains(r, "Verify this e-mail address first")

    def test_send_verification_works_for_unverified(self):
        self.ac.post(reverse("staff_credentials", args=[self.other.pk]), {"action": "send_verification"})
        self.assertEqual(self.events(), ["verify_email"])

    def test_delivery_failure_is_reported_not_hidden(self):
        self.mock_post.return_value = mock.Mock(status_code=500)
        with mock.patch("crm.auth_tokens.time.sleep"):
            r = self.act("send_reset", follow=True)
        self.assertContains(r, "could not be handed")
        self.assertEqual(AuthToken.objects.get().delivery_status, AuthToken.DELIVERY_FAILED)

    def test_admin_reset_requests_are_capped_per_hour(self):
        for _ in range(5):
            self.act("send_reset")
        self.act("send_reset")
        self.assertEqual(len(self.events()), 5)


class SetPassword(Base):
    NEW = "Admin-Set-Passw0rd!"

    def test_admin_sets_password_and_person_is_signed_out(self):
        r = self.act("set_password", new_password1=self.NEW, new_password2=self.NEW)
        self.assertEqual(r.status_code, 302)
        self.staff.refresh_from_db()
        self.assertTrue(self.staff.check_password(self.NEW))
        self.assertEqual(self.sc.get(reverse("dashboard")).status_code, 302)       # old session dead
        self.assertTrue(AuditLog.objects.filter(action="staff_password_set").exists())
        self.assertIn("password_changed", self.events())

    def test_weak_or_mismatched_password_rejected(self):
        self.assertTrue(self.act("set_password", new_password1="12345678", new_password2="12345678").context["pw_form"].errors)
        self.assertTrue(self.act("set_password", new_password1=self.NEW, new_password2="x").context["pw_form"].errors)
        self.staff.refresh_from_db(); self.assertTrue(self.staff.check_password("Old-Passw0rd!x"))

    def test_cannot_set_own_password_here(self):
        r = self.ac.post(reverse("staff_credentials", args=[self.admin.pk]), {"action": "set_password", "new_password1": self.NEW, "new_password2": self.NEW})
        self.assertEqual(r.status_code, 302)
        self.admin.refresh_from_db(); self.assertFalse(self.admin.check_password(self.NEW))

    def test_staff_without_permission_cannot_set_a_password(self):
        self.assertEqual(self.sc.post(reverse("staff_credentials", args=[self.other.pk]), {"action": "set_password", "new_password1": self.NEW, "new_password2": self.NEW}).status_code, 403)

    def test_unknown_action_does_nothing(self):
        self.assertEqual(self.act("make_me_admin").status_code, 302)
        self.assertEqual(self.mock_post.call_count, 0)


class StaffEditUnverifies(Base):
    def test_changing_email_in_staff_edit_marks_it_unverified(self):
        form = {"full_name": "Rahul Sharma", "email": "changed@kota.test", "phone": "", "status": "active",
                "role": "sales_executive"}   # the form posts a role KEY, not a primary key
        self.ac.post(reverse("staff_edit", args=[self.staff.pk]), form)
        self.assertFalse(StaffProfile.objects.get(user=self.staff).email_verified)
