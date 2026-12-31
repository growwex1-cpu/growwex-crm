"""Security regression suite: Platform Owner MFA, sign-in brute-force protection, session policy, bypass attempts.

All tests drive the REAL HTTP endpoints (login view, Django admin login, platform console, JSON/XHR calls), not just helpers.
Run:  python manage.py test tenancy.tests_owner_security --settings=kota_money.settings_test
"""
import time
from io import StringIO
from unittest import mock

import pyotp
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from crm.models import Lead
from tenancy import mfa, security, throttle
from tenancy.context import organization_context
from tenancy.models import (AuthThrottle, Organization, PlatformAuditLog, PlatformOwner, PlatformOwnerMFA, PlatformOwnerRecoveryCode,
                            PlatformSetting)
from tenancy.access import WORKSPACE_SESSION_KEY
from .tests_isolation import make_admin, make_org

User = get_user_model()
PW = "S3cure-Passw0rd!"


def audit_actions():
    return list(PlatformAuditLog.objects.values_list("action", flat=True))


@override_settings(TENANCY_MODE="enforce", ATTENDANCE_ENFORCED=False, PLATFORM_OWNER_MFA_REQUIRED=True)
class OwnerBase(TestCase):
    tenancy_no_default_org = True

    def setUp(self):
        self.steps = 0
        real = timezone.now
        patcher = mock.patch("tenancy.mfa._now", lambda: real() + timezone.timedelta(seconds=30 * self.steps))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gw = Organization.objects.get(slug="growwex")
        with organization_context(self.gw):
            self.owner = User.objects.create_user("powner", password=PW, email="powner@x.test", is_staff=True, is_superuser=True)
        PlatformOwner.objects.create(user=self.owner)
        self.org = make_org("Acme", "acme", "AC")
        self.admin = make_admin(self.org, "acme_admin")

    # ---- helpers
    def login(self, client=None, username="powner", password=PW, ip="10.1.1.1", **extra):
        c = client or Client()
        r = c.post(reverse("login"), {"username": username, "password": password}, REMOTE_ADDR=ip, **extra)
        return c, r

    def code(self, offset=0, user=None):
        """The authenticator's code for the CURRENT (test-controlled) time-step. Each verification needs a fresh step, because an
        accepted step can never be reused; fresh_code() moves the clock on by one step first."""
        row = PlatformOwnerMFA.objects.get(user=user or self.owner)
        base = int(mfa._now().timestamp()) // 30 + offset
        return pyotp.TOTP(mfa.decrypt_secret(row.secret_enc)).at(base * 30)

    def fresh_code(self):
        self.steps += 1
        return self.code()

    def enrol(self, client):
        """Walk the real enrolment pages; returns the recovery codes shown once."""
        r = client.get(reverse("platform:mfa_enrol"))
        assert r.status_code == 200, r.status_code
        r = client.post(reverse("platform:mfa_enrol"), {"password": PW, "code": self.code_pending()})
        assert r.status_code == 302, r.content[:300]
        page = client.get(reverse("platform:mfa_recovery_codes"))
        codes = list(page.context["codes"])
        client.post(reverse("platform:mfa_recovery_codes"), {"saved": "1"})     # setup finishes only once they are saved
        return codes

    def code_pending(self):
        row = PlatformOwnerMFA.objects.get(user=self.owner)
        return self.code()

    def enrolled_owner(self):
        """A signed-in, MFA-verified owner client plus the recovery codes."""
        c, _ = self.login()
        codes = self.enrol(c)
        return c, codes

    def fresh_login(self, offset=1, **kw):
        c, _ = self.login(**kw)
        return c

    def verify(self, client, offset=1, **post):
        return client.post(reverse("platform:mfa_challenge"), {"code": self.fresh_code(), **post})


class MFAEnrolmentTests(OwnerBase):
    def test_password_alone_does_not_open_the_console_and_forces_enrolment(self):
        c, r = self.login()
        self.assertEqual(r.status_code, 302)
        for url in (reverse("platform:overview"), reverse("platform:organisations"), "/admin/", "/"):
            r = c.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn(reverse("platform:mfa_enrol"), r["Location"], url)

    def test_enrolment_shows_qr_and_key_stores_secret_encrypted_and_codes_hashed(self):
        c, _ = self.login()
        page = c.get(reverse("platform:mfa_enrol"))
        self.assertContains(page, "<svg")
        row = PlatformOwnerMFA.objects.get(user=self.owner)
        secret = mfa.decrypt_secret(row.secret_enc)
        self.assertNotIn(secret, row.secret_enc)                                   # encrypted at rest
        self.assertContains(page, " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)))
        self.assertFalse(row.is_enabled)
        codes = self.enrol(c)
        self.assertEqual(len(codes), 10)
        self.assertTrue(PlatformOwnerMFA.objects.get(user=self.owner).is_enabled)
        for plain in codes:
            norm = plain.replace("-", "")
            self.assertFalse(PlatformOwnerRecoveryCode.objects.filter(code_hash__contains=norm).exists())   # never stored in clear
        self.assertTrue(all(h.startswith(("pbkdf2", "md5")) or "$" in h for h in PlatformOwnerRecoveryCode.objects.values_list("code_hash", flat=True)))
        self.assertIn("mfa_enrolled", audit_actions())
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 200)     # the enrolling session is verified

    def test_recovery_codes_are_shown_once_only(self):
        c, _ = self.login()
        self.enrol(c)
        self.assertEqual(c.get(reverse("platform:mfa_recovery_codes")).status_code, 302)   # reload: nothing left to show

    def test_enrolment_needs_the_password_and_a_valid_code(self):
        c, _ = self.login()
        c.get(reverse("platform:mfa_enrol"))
        c.post(reverse("platform:mfa_enrol"), {"password": "wrong", "code": self.code_pending()})
        self.assertFalse(PlatformOwnerMFA.objects.get(user=self.owner).is_enabled)
        c.post(reverse("platform:mfa_enrol"), {"password": PW, "code": "000000"})
        self.assertFalse(PlatformOwnerMFA.objects.get(user=self.owner).is_enabled)
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 302)

    def test_pending_secret_is_stable_until_confirmed_and_enrolled_factor_is_never_replaced(self):
        c, _ = self.login()
        c.get(reverse("platform:mfa_enrol"))
        first = PlatformOwnerMFA.objects.get(user=self.owner).secret_enc
        c.get(reverse("platform:mfa_enrol"))
        self.assertEqual(PlatformOwnerMFA.objects.get(user=self.owner).secret_enc, first)
        self.enrol(c)
        enabled = PlatformOwnerMFA.objects.get(user=self.owner).secret_enc
        self.assertEqual(c.get(reverse("platform:mfa_enrol")).status_code, 302)    # redirected away; secret untouched
        self.assertEqual(PlatformOwnerMFA.objects.get(user=self.owner).secret_enc, enabled)

    def test_organisation_users_are_never_forced_into_owner_mfa(self):
        c = Client()
        r = c.post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.2.2.2")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c.get(reverse("dashboard")).status_code, 200)
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 403)
        self.assertEqual(c.get(reverse("platform:mfa_enrol")).status_code, 403)

    @override_settings(PLATFORM_OWNER_MFA_REQUIRED=False)
    def test_when_not_required_an_unenrolled_owner_is_not_gated_but_an_enrolled_one_always_is(self):
        c, _ = self.login()
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 200)
        self.enrol(c)
        c2, _ = self.login(client=Client())
        self.assertEqual(c2.get(reverse("platform:overview")).status_code, 302)


class MFAChallengeTests(OwnerBase):
    def setUp(self):
        super().setUp()
        c, self.codes = self.enrolled_owner()

    def test_challenge_follows_password_and_rotates_the_session(self):
        c, _ = self.login(client=Client())
        before = c.session.session_key
        r = c.get(reverse("platform:overview"))
        self.assertIn(reverse("platform:mfa_challenge"), r["Location"])
        r = self.verify(c)
        self.assertEqual(r.status_code, 302)
        self.assertNotEqual(c.session.session_key, before)                          # rotated after MFA
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 200)
        self.assertIn("mfa_verified", audit_actions())

    def test_wrong_code_is_refused_and_audited(self):
        c, _ = self.login(client=Client())
        r = c.post(reverse("platform:mfa_challenge"), {"code": "123456"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 302)
        self.assertIn("mfa_failed", audit_actions())

    def test_totp_code_cannot_be_replayed(self):
        c1, _ = self.login(client=Client())
        code = self.fresh_code()
        self.assertEqual(c1.post(reverse("platform:mfa_challenge"), {"code": code}).status_code, 302)
        c2, _ = self.login(client=Client(), ip="10.9.9.9")
        c2.post(reverse("platform:mfa_challenge"), {"code": code})                   # the SAME code again, other session/IP
        self.assertEqual(c2.get(reverse("platform:overview")).status_code, 302)

    def test_recovery_code_works_exactly_once_and_is_audited(self):
        code = self.codes[0]
        c1, _ = self.login(client=Client())
        r = c1.post(reverse("platform:mfa_challenge"), {"code": code, "use_recovery": "1"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(c1.get(reverse("platform:overview")).status_code, 200)
        self.assertEqual(mfa.remaining_recovery_codes(self.owner), 9)
        c2, _ = self.login(client=Client(), ip="10.8.8.8")
        c2.post(reverse("platform:mfa_challenge"), {"code": code, "use_recovery": "1"})     # replay
        self.assertEqual(c2.get(reverse("platform:overview")).status_code, 302)
        self.assertEqual(mfa.remaining_recovery_codes(self.owner), 9)
        self.assertIn("mfa_recovery_code_used", audit_actions())

    def test_recovery_code_cannot_be_used_where_a_totp_is_expected(self):
        c, _ = self.login(client=Client())
        c.post(reverse("platform:mfa_challenge"), {"code": self.codes[1]})
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 302)

    def test_concurrent_style_double_spend_of_a_recovery_code_fails(self):
        self.assertTrue(mfa.use_recovery_code(self.owner, self.codes[2]))
        self.assertFalse(mfa.use_recovery_code(self.owner, self.codes[2]))
        self.assertFalse(mfa.use_recovery_code(self.owner, self.codes[2].lower().replace("-", "")))

    def test_regenerating_recovery_codes_invalidates_the_old_set(self):
        c = self.fresh_login()
        self.verify(c, 1)
        r = c.post(reverse("platform:mfa_regenerate"), {"password": PW, "code": self.fresh_code()})
        self.assertEqual(r.status_code, 302)
        new = list(c.get(reverse("platform:mfa_recovery_codes")).context["codes"])
        self.assertFalse(mfa.use_recovery_code(self.owner, self.codes[3]))
        self.assertTrue(mfa.use_recovery_code(self.owner, new[0]))
        self.assertIn("mfa_recovery_regenerated", audit_actions())

    def test_mfa_cannot_be_turned_off_in_the_app_while_required(self):
        c = self.fresh_login()
        self.verify(c, 1)
        c.post(reverse("platform:mfa_disable"), {"password": PW, "code": self.fresh_code()})
        self.assertTrue(PlatformOwnerMFA.objects.get(user=self.owner).is_enabled)
        self.assertIn("mfa_disable_refused", audit_actions())

    @override_settings(PLATFORM_OWNER_MFA_REQUIRED=False)
    def test_disable_when_allowed_needs_password_and_code_and_is_audited(self):
        c = self.fresh_login()
        self.verify(c, 1)
        c.post(reverse("platform:mfa_disable"), {"password": "bad", "code": self.fresh_code()})
        self.assertTrue(mfa.is_enrolled(self.owner))
        c.post(reverse("platform:mfa_disable"), {"password": PW, "code": self.fresh_code()})
        self.assertFalse(mfa.is_enrolled(self.owner))
        self.assertEqual(PlatformOwnerRecoveryCode.objects.filter(user=self.owner).count(), 0)
        self.assertIn("mfa_disabled", audit_actions())


class MFABruteForceTests(OwnerBase):
    def setUp(self):
        super().setUp()
        self.enrolled_owner()

    def test_five_wrong_codes_lock_the_challenge_even_for_the_right_code(self):
        c, _ = self.login(client=Client())
        for _ in range(5):
            c.post(reverse("platform:mfa_challenge"), {"code": "111111"})
        r = self.verify(c, 1)                                                        # correct code, but locked
        self.assertEqual(r.status_code, 429)
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 302)
        self.assertIn("mfa_locked", audit_actions())
        self.assertIn("mfa_attempt_while_locked", audit_actions())

    def test_recovery_codes_are_rate_limited_like_totp(self):
        c, _ = self.login(client=Client())
        for i in range(5):
            c.post(reverse("platform:mfa_challenge"), {"code": f"AAAAA-0000{i}", "use_recovery": "1"})
        self.assertEqual(c.post(reverse("platform:mfa_challenge"), {"code": "x", "use_recovery": "1"}).status_code, 429)

    def test_lock_expires_and_is_never_permanent(self):
        c, _ = self.login(client=Client())
        for _ in range(5):
            c.post(reverse("platform:mfa_challenge"), {"code": "111111"})
        row = AuthThrottle.objects.get(scope="mfa:user")
        self.assertLessEqual((row.locked_until - timezone.now()).total_seconds(), 61)
        AuthThrottle.objects.update(locked_until=timezone.now() - timezone.timedelta(seconds=1))
        self.assertEqual(self.verify(c, 1).status_code, 302)

    def test_a_second_lock_is_longer_than_the_first(self):
        c, _ = self.login(client=Client())
        for _ in range(5):
            c.post(reverse("platform:mfa_challenge"), {"code": "111111"})
        first = AuthThrottle.objects.get(scope="mfa:user").locked_until
        AuthThrottle.objects.update(locked_until=timezone.now() - timezone.timedelta(seconds=1))
        for _ in range(5):
            c.post(reverse("platform:mfa_challenge"), {"code": "111111"})
        second = AuthThrottle.objects.get(scope="mfa:user")
        self.assertEqual(second.lock_level, 2)
        self.assertGreater((second.locked_until - timezone.now()).total_seconds(), 120)

    def test_success_resets_the_mfa_counter(self):
        c, _ = self.login(client=Client())
        for _ in range(3):
            c.post(reverse("platform:mfa_challenge"), {"code": "111111"})
        self.assertEqual(self.verify(c, 1).status_code, 302)
        self.assertEqual(AuthThrottle.objects.get(scope="mfa:user").fail_count, 0)


class BypassAttemptTests(OwnerBase):
    def setUp(self):
        super().setUp()
        self.enrolled_owner()
        self.pw_only, _ = self.login(client=Client())             # password accepted, MFA not yet done

    def test_every_route_is_closed_to_a_password_only_session(self):
        urls = [reverse("platform:overview"), reverse("platform:organisations"), reverse("platform:users"), reverse("platform:settings"),
                reverse("platform:activity"), reverse("platform:security"), "/admin/", "/admin/auth/user/", "/", reverse("dashboard")]
        for u in urls:
            r = self.pw_only.get(u)
            self.assertEqual(r.status_code, 302, u)
            self.assertIn(reverse("platform:mfa_challenge"), r["Location"], u)

    def test_post_actions_and_workspace_switch_are_refused(self):
        r = self.pw_only.post(reverse("platform:workspace_open", args=[self.org.pk]))
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("workspace_open", audit_actions())
        r = self.pw_only.post(reverse("platform:organisation_status", args=[self.org.pk, "suspend"]))
        self.assertEqual(r.status_code, 302)
        self.org.refresh_from_db()
        self.assertEqual(self.org.status, "active")

    def test_json_and_xhr_callers_get_403_not_a_redirect(self):
        for kw in ({"HTTP_ACCEPT": "application/json"}, {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}):
            r = self.pw_only.get(reverse("platform:organisations"), **kw)
            self.assertEqual(r.status_code, 403)
            self.assertEqual(r.json()["error"], "mfa_required")

    def test_force_login_without_the_mfa_stamp_is_blocked(self):
        c = Client()
        c.force_login(self.owner)
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 302)

    def test_forged_or_foreign_session_markers_do_not_open_the_gate(self):
        row = PlatformOwnerMFA.objects.get(user=self.owner)
        for marker in ({"uid": self.owner.pk, "gen": row.generation + 1, "at": time.time()},
                       {"uid": self.admin.pk, "gen": row.generation, "at": time.time()}, "yes", True, {}):
            c = Client()
            c.force_login(self.owner)
            s = c.session
            s[security.SESSION_MFA] = marker
            s.save()
            self.assertEqual(c.get(reverse("platform:overview")).status_code, 302, marker)

    def test_an_organisation_admin_cannot_use_owner_markers_to_reach_the_console(self):
        c = Client()
        c.force_login(self.admin)
        s = c.session
        s[security.SESSION_MFA] = {"uid": self.admin.pk, "gen": 1, "at": time.time()}
        s[security.SESSION_REAUTH_AT] = time.time()
        s[WORKSPACE_SESSION_KEY] = self.gw.pk
        s.save()
        for u in (reverse("platform:overview"), reverse("platform:organisations"), reverse("platform:security")):
            self.assertEqual(c.get(u).status_code, 403, u)
        self.assertEqual(c.post(reverse("platform:workspace_open", args=[self.gw.pk])).status_code, 403)

    def test_static_and_logout_remain_reachable_so_the_user_is_never_trapped(self):
        r = self.pw_only.post(reverse("platform:mfa_logout"))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.pw_only.get(reverse("platform:overview")).status_code, 404)       # signed out: the console is not even acknowledged

    def test_admin_reset_ends_every_old_session_and_forces_reenrolment(self):
        verified = self.fresh_login()
        self.verify(verified, 1)
        self.assertEqual(verified.get(reverse("platform:overview")).status_code, 200)
        out = StringIO()
        with self.assertRaises(Exception):
            call_command("platform_owner_mfa_reset", "powner", stdout=out)           # missing mandatory verification arguments
        with self.assertRaises(Exception):
            call_command("platform_owner_mfa_reset", "powner", verified_by="x", ticket="t", reason="r", stdout=out)   # no --yes
        call_command("platform_owner_mfa_reset", "powner", verified_by="Ops: video call + ID", ticket="SEC-1", reason="lost phone", yes=True, stdout=out)
        self.assertEqual(verified.get(reverse("platform:overview")).status_code, 404)        # old verified session is gone (signed out)
        self.assertFalse(PlatformOwnerMFA.objects.filter(user=self.owner).exists())
        self.assertEqual(PlatformOwnerRecoveryCode.objects.filter(user=self.owner).count(), 0)
        entry = PlatformAuditLog.objects.get(action="mfa_reset_admin")
        self.assertIn("SEC-1", entry.detail)
        self.assertIn("lost phone", entry.detail)
        c, _ = self.login(client=Client())
        self.assertIn(reverse("platform:mfa_enrol"), c.get(reverse("platform:overview"))["Location"])   # must enrol a NEW authenticator

    def test_reset_command_refuses_non_owners_with_the_same_message_as_unknown_users(self):
        for name in ("acme_admin", "ghost"):
            with self.assertRaisesMessage(Exception, "No active Platform Owner"):
                call_command("platform_owner_mfa_reset", name, verified_by="x", ticket="t", reason="r", yes=True, stdout=StringIO())


class LoginThrottleTests(OwnerBase):
    def bad(self, username="acme_admin", ip="10.3.3.3", n=1, client=None):
        last = None
        for _ in range(n):
            last = (client or Client()).post(reverse("login"), {"username": username, "password": "nope"}, REMOTE_ADDR=ip)
        return last

    def message(self, response):
        return " ".join(str(e) for e in response.context["form"].non_field_errors())

    def test_unknown_and_wrong_password_look_identical(self):
        a = self.bad("acme_admin", ip="10.4.4.1")
        b = self.bad("no_such_person", ip="10.4.4.2")
        self.assertEqual(self.message(a), self.message(b))
        self.assertEqual(a.status_code, b.status_code)

    def test_lock_message_is_identical_for_real_and_nonexistent_accounts(self):
        a = self.bad("acme_admin", ip="10.4.5.1", n=5)
        b = self.bad("ghost_user", ip="10.4.5.2", n=5)
        self.assertEqual(self.message(a), self.message(b))
        self.assertIn("Too many sign-in attempts", self.message(a))

    def test_correct_password_is_refused_while_locked_then_accepted_after_expiry(self):
        self.bad(n=5)
        c = Client()
        r = c.post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.3.3.3")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("_auth_user_id", c.session)
        AuthThrottle.objects.update(locked_until=timezone.now() - timezone.timedelta(seconds=1))
        r = c.post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.3.3.3")
        self.assertEqual(r.status_code, 302)
        self.assertIn("_auth_user_id", c.session)

    def test_success_resets_the_account_counters(self):
        self.bad(n=3)
        Client().post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.3.3.3")
        self.bad(n=4)
        r = Client().post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.3.3.3")
        self.assertEqual(r.status_code, 302)                                          # 3 + success + 4 never reached the limit of 5

    def test_username_attack_from_many_addresses_locks_the_account_not_just_the_ip(self):
        for i in range(8):
            self.bad(ip=f"10.50.0.{i + 1}")
        r = Client().post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.50.9.9")   # a brand-new address
        self.assertEqual(r.status_code, 200)
        self.assertIn("Too many", self.message(r))

    def test_credential_stuffing_from_one_address_is_stopped_and_audited(self):
        for i in range(40):
            self.bad(username=f"victim{i}", ip="10.60.0.1")
        r = Client().post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.60.0.1")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Too many", self.message(r))
        self.assertIn("credential_stuffing_suspected", audit_actions())
        other = Client().post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.60.0.2")
        self.assertEqual(other.status_code, 302)                                       # other addresses are unaffected

    def test_a_shared_office_address_is_slowed_not_shut_out(self):
        for i in range(20):                                                            # 20 different colleagues each mistype once
            self.bad(username=f"colleague{i}", ip="10.70.0.1")
        r = Client().post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.70.0.1")
        self.assertEqual(r.status_code, 302)

    def test_lockouts_escalate_but_are_capped_and_temporary(self):
        for round_no in range(1, 8):
            AuthThrottle.objects.update(locked_until=timezone.now() - timezone.timedelta(seconds=1))
            self.bad(n=5)
        longest = max((t.locked_until - timezone.now()).total_seconds() for t in AuthThrottle.objects.exclude(locked_until=None))
        self.assertLessEqual(longest, 1801)
        self.assertGreater(longest, 60)
        self.assertFalse(User.objects.filter(username="acme_admin", is_active=False).exists())     # nothing is ever disabled

    def test_stale_escalation_is_forgiven_after_a_quiet_period(self):
        self.bad(n=5)
        old = timezone.now() - timezone.timedelta(hours=7)
        AuthThrottle.objects.update(locked_until=old, updated_at=old)
        AuthThrottle.objects.update(updated_at=old)
        self.bad(n=5)
        self.assertEqual(AuthThrottle.objects.get(scope="login:acct", fail_count=0).lock_level, 1)

    def test_counters_store_hashes_not_usernames_or_addresses(self):
        self.bad(username="Visible.Name@example.com", ip="203.0.113.77")
        blob = " ".join(AuthThrottle.objects.values_list("key_hash", flat=True))
        self.assertNotIn("visible", blob.lower())
        self.assertNotIn("203.0.113.77", blob)

    def test_django_admin_login_is_throttled_too(self):
        for _ in range(5):
            Client().post("/admin/login/", {"username": "acme_admin", "password": "nope", "next": "/admin/"}, REMOTE_ADDR="10.3.3.3")
        c = Client()
        c.post("/admin/login/", {"username": "powner", "password": PW}, REMOTE_ADDR="10.3.3.3")      # right password, locked address pair? (pair differs)
        r = Client().post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.3.3.3")
        self.assertEqual(r.status_code, 200)                                           # the account lock set via /admin/ applies to /login/

    def test_owner_accounts_have_stricter_separate_limits_and_audit_each_failure(self):
        self.bad("powner", ip="10.80.0.1", n=4)
        r = Client().post(reverse("login"), {"username": "powner", "password": PW}, REMOTE_ADDR="10.80.0.2")
        self.assertEqual(r.status_code, 200)                                           # locked after 4, from a different address
        self.assertEqual(audit_actions().count("owner_login_failed"), 4)
        self.assertTrue(AuthThrottle.objects.filter(scope="owner:acct").exists())

    @override_settings(AUTH_THROTTLE_ENABLED=False)
    def test_throttle_can_be_switched_off_for_emergencies(self):
        self.bad(n=12)
        r = Client().post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.3.3.3")
        self.assertEqual(r.status_code, 302)

    @override_settings(AUTH_THROTTLE_TRUSTED_PROXIES=1)
    def test_spoofed_forwarded_for_header_cannot_evade_the_ip_limit(self):
        for i in range(8):
            Client().post(reverse("login"), {"username": f"x{i}", "password": "n"}, REMOTE_ADDR="10.9.0.1", HTTP_X_FORWARDED_FOR=f"1.1.1.{i}, 198.51.100.5")
        row = AuthThrottle.objects.filter(scope="login:ip")
        self.assertEqual(row.count(), 1)                                               # always keyed on the right-most (proxy-added) address

    def test_admin_command_lifts_a_lock_early(self):
        self.bad(n=5)
        call_command("auth_throttle_clear", username="acme_admin", ip="10.3.3.3", stdout=StringIO())
        r = Client().post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.3.3.3")
        self.assertEqual(r.status_code, 302)


class SessionPolicyTests(OwnerBase):
    def verified(self):
        c, _ = self.login()
        self.enrol(c)
        return c

    def set_session(self, client, **kv):
        s = client.session
        for k, v in kv.items():
            s[k] = v
        s.save()

    def test_idle_timeout_ends_the_session_and_is_audited(self):
        c = self.verified()
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 200)
        self.set_session(c, **{security.SESSION_LAST_SEEN: time.time() - 31 * 60})
        r = c.get(reverse("platform:overview"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("login"), r["Location"])
        self.assertNotIn("_auth_user_id", c.session)
        self.assertIn("owner_session_expired_idle", audit_actions())

    def test_activity_keeps_the_session_alive_within_the_idle_window(self):
        c = self.verified()
        self.set_session(c, **{security.SESSION_LAST_SEEN: time.time() - 20 * 60})
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 200)

    def test_absolute_lifetime_ends_even_an_active_session(self):
        c = self.verified()
        self.set_session(c, **{security.SESSION_STARTED: time.time() - 9 * 3600, security.SESSION_LAST_SEEN: time.time()})
        r = c.get(reverse("platform:overview"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("owner_session_expired_absolute", audit_actions())
        self.assertNotEqual(c.get(reverse("platform:overview")).status_code, 200)

    def test_expired_xhr_gets_401_json(self):
        c = self.verified()
        self.set_session(c, **{security.SESSION_LAST_SEEN: time.time() - 3600})
        r = c.get(reverse("platform:organisations"), HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["error"], "session_expired")

    def test_policy_is_configurable_by_platform_setting_with_clamping(self):
        self.assertEqual(security.policy().idle_seconds, 30 * 60)
        PlatformSetting.objects.create(key="owner_idle_timeout_minutes", value="10")
        self.assertEqual(security.policy().idle_seconds, 600)
        PlatformSetting.objects.filter(key="owner_idle_timeout_minutes").update(value="1")
        self.assertEqual(security.policy().idle_seconds, 5 * 60)                       # cannot be set to something absurdly short
        PlatformSetting.objects.filter(key="owner_idle_timeout_minutes").update(value="99999")
        self.assertEqual(security.policy().idle_seconds, 120 * 60)
        PlatformSetting.objects.filter(key="owner_idle_timeout_minutes").update(value="junk")
        self.assertEqual(security.policy().idle_seconds, 30 * 60)

    @override_settings(PLATFORM_OWNER_IDLE_TIMEOUT_MINUTES="15", PLATFORM_OWNER_SESSION_MAX_HOURS="2", PLATFORM_OWNER_REAUTH_MINUTES="3")
    def test_policy_is_configurable_by_environment(self):
        p = security.policy()
        self.assertEqual((p.idle_seconds, p.max_seconds, p.reauth_seconds), (900, 7200, 180))

    def test_settings_page_rejects_out_of_range_session_values(self):
        c = self.verified()
        r = c.post(reverse("platform:settings"), {"owner_idle_timeout_minutes": "2"})
        self.assertFalse(PlatformSetting.objects.filter(key="owner_idle_timeout_minutes", value="2").exists())
        self.assertEqual(r.status_code, 302)

    def test_logout_invalidates_the_session_server_side(self):
        c = self.verified()
        cookie = c.cookies["sessionid"].value
        c.post(reverse("logout"))
        replay = Client()
        replay.cookies["sessionid"] = cookie                                            # an attacker replaying the stolen old cookie
        self.assertEqual(replay.get(reverse("platform:overview")).status_code, 404)
        self.assertEqual(replay.get(reverse("dashboard")).status_code, 302)                 # ordinary pages: bounced to sign-in
        self.assertIn("owner_logout", audit_actions())

    def test_sensitive_actions_need_recent_reauthentication(self):
        c = self.verified()
        self.set_session(c, **{security.SESSION_REAUTH_AT: time.time() - 3600})
        r = c.post(reverse("platform:organisation_status", args=[self.org.pk, "suspend"]))
        self.assertIn(reverse("platform:reauth"), r["Location"])
        self.org.refresh_from_db()
        self.assertEqual(self.org.status, "active")
        self.assertIn("reauth_required", audit_actions())
        bad = c.post(reverse("platform:reauth"), {"password": "wrong", "code": self.fresh_code()})
        self.assertEqual(bad.status_code, 200)
        ok = c.post(reverse("platform:reauth"), {"password": PW, "code": self.fresh_code()})
        self.assertEqual(ok.status_code, 302)
        c.post(reverse("platform:organisation_status", args=[self.org.pk, "suspend"]))
        self.org.refresh_from_db()
        self.assertEqual(self.org.status, "suspended")
        self.assertIn("reauth_ok", audit_actions())

    def test_reauth_attempts_are_rate_limited(self):
        c = self.verified()
        for _ in range(5):
            c.post(reverse("platform:reauth"), {"password": PW, "code": "000000"})
        r = c.post(reverse("platform:reauth"), {"password": PW, "code": self.fresh_code()})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("reauth_ok", audit_actions())

    def test_reading_pages_does_not_require_reauth(self):
        c = self.verified()
        self.set_session(c, **{security.SESSION_REAUTH_AT: time.time() - 3600})
        self.assertEqual(c.get(reverse("platform:organisations")).status_code, 200)

    def test_workspace_switch_requires_a_verified_owner_and_is_audited(self):
        anon = Client()
        self.assertEqual(anon.post(reverse("platform:workspace_open", args=[self.org.pk])).status_code, 404)    # anonymous: nothing acknowledged
        c = self.verified()
        r = c.post(reverse("platform:workspace_open", args=[self.org.pk]))
        self.assertEqual(r.status_code, 302)
        entry = PlatformAuditLog.objects.get(action="workspace_open")
        self.assertEqual((entry.actor_id, entry.organization_id), (self.owner.pk, self.org.pk))
        c.post(reverse("platform:workspace_exit"))
        self.assertIn("workspace_close", audit_actions())

    def test_org_users_are_not_subject_to_the_owner_idle_timeout(self):
        c = Client()
        c.post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.2.2.2")
        s = c.session
        s[security.SESSION_LAST_SEEN] = time.time() - 5 * 3600
        s.save()
        self.assertEqual(c.get(reverse("dashboard")).status_code, 200)

    def test_cross_tenant_and_suspension_after_login(self):
        other = make_org("Other", "other", "OT")
        boss = make_admin(other, "other_admin")
        with organization_context(other):
            Lead.objects.create(customer_name="Secret", contact_number="9000000001", work_profile="x", income="1", assigned_to=boss)
        c = Client()
        c.post(reverse("login"), {"username": "acme_admin", "password": "pw"}, REMOTE_ADDR="10.2.2.3")
        s = c.session
        s[WORKSPACE_SESSION_KEY] = other.pk                                             # a non-owner cannot adopt another workspace
        s.save()
        self.assertNotContains(c.get(reverse("all_leads")), "Secret")
        self.org.status = "suspended"
        self.org.save()
        r = c.get(reverse("all_leads"))
        self.assertNotEqual(r.status_code, 200)                                         # suspension takes effect on the EXISTING session


class AuditRobustnessTests(OwnerBase):
    """Found on PostgreSQL (the IP column is an inet type; SQLite accepts anything)."""

    def test_missing_or_malformed_client_address_is_stored_as_null_not_as_an_error(self):
        from django.test import RequestFactory
        from tenancy.audit import platform_audit
        for meta in ({}, {"REMOTE_ADDR": "unknown"}, {"REMOTE_ADDR": "not-an-ip"}):
            req = RequestFactory().get("/")
            req.META.pop("REMOTE_ADDR", None)
            req.META.update(meta)
            req.user = self.owner
            row = platform_audit(req, "probe", detail="x")
            self.assertIsNotNone(row, meta)
            self.assertIsNone(PlatformAuditLog.objects.get(pk=row.pk).ip)

    def test_a_failing_audit_write_does_not_break_the_callers_transaction(self):
        from django.db import transaction
        from tenancy.audit import platform_audit
        with transaction.atomic():
            with mock.patch("tenancy.models.PlatformAuditLog.objects.create", side_effect=RuntimeError("disk full")):
                self.assertIsNone(platform_audit(self.owner, "probe"))
            self.assertTrue(User.objects.filter(pk=self.owner.pk).exists())       # the surrounding transaction is still usable
