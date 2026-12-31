"""Stage 4: passkeys (real ES256 signatures verified by py_webauthn), MFA gate, sessions, step-up, key ring."""
import hashlib
import json
import secrets
import struct

import cbor2
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from webauthn.helpers import bytes_to_base64url as b64

from . import mfa, security
from .models import Organization, PlatformAuditLog, PlatformOwner, PlatformOwnerMFA, UserSession, WebAuthnCredential
from .services import create_org_admin

User = get_user_model()
ORIGIN, RP, PW = "https://crm.test", "crm.test", "Str0ng-pass-word!"


class Device:
    """A software authenticator."""
    def __init__(self):
        self.key, self.cid, self.count = ec.generate_private_key(ec.SECP256R1()), secrets.token_bytes(32), 0

    def _client(self, kind, challenge, origin):
        return json.dumps({"type": kind, "challenge": challenge, "origin": origin}).encode()

    def _auth_data(self, rp, flags, extra=b""):
        self.count += 1
        return hashlib.sha256(rp.encode()).digest() + bytes([flags]) + struct.pack(">I", self.count) + extra

    def create(self, options, origin=ORIGIN, rp=RP, flags=0x45):
        n = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        data = self._auth_data(rp, flags, bytes(16) + struct.pack(">H", len(self.cid)) + self.cid + cose)
        return {"id": b64(self.cid), "rawId": b64(self.cid), "type": "public-key", "response": {
            "clientDataJSON": b64(self._client("webauthn.create", options["challenge"], origin)),
            "attestationObject": b64(cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data}))}}

    def get(self, options, origin=ORIGIN, rp=RP, flags=0x05, tamper=False):
        client = self._client("webauthn.get", options["challenge"], origin)
        data = self._auth_data(rp, flags)
        sig = self.key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        if tamper:
            sig = self.key.sign(b"something else", ec.ECDSA(hashes.SHA256()))
        return {"id": b64(self.cid), "rawId": b64(self.cid), "type": "public-key", "response": {
            "clientDataJSON": b64(client), "authenticatorData": b64(data), "signature": b64(sig), "userHandle": None}}


@override_settings(ORG_ADMIN_MFA_REQUIRED=True, PLATFORM_OWNER_MFA_REQUIRED=True, ATTENDANCE_ENFORCED=False,
                   WEBAUTHN_RP_ID=RP, WEBAUTHN_ALLOWED_ORIGINS=ORIGIN, AUTH_THROTTLE_ENABLED=False)
class Stage4Tests(TestCase):
    def setUp(self):
        self.org = Organization.objects.first()
        self.admin, _ = create_org_admin(self.org, "orgboss", "o@example.com", "Org")
        self.admin.set_password(PW)
        self.admin.save()

    def login(self):
        c = Client()
        c.force_login(self.admin)
        return c

    def post(self, c, name, body):
        return c.post(reverse(f"account:{name}"), json.dumps(body), content_type="application/json")

    def register(self, c, device, password=PW, **kw):
        r = self.post(c, "passkey_register_options", {"password": password})
        if r.status_code != 200:
            return r
        return self.post(c, "passkey_register_verify", {"credential": device.create(r.json(), **kw), "name": "Laptop"})

    def enrolled(self):
        c, device = self.login(), Device()
        self.assertEqual(self.register(c, device).status_code, 200)
        c.get(reverse("account:mfa_recovery_codes"))
        c.post(reverse("account:mfa_recovery_codes"), {"saved": "1"})
        return c, device

    def sign_in_with(self, c, device, **kw):
        r = self.post(c, "passkey_auth_options", {"purpose": "login"})
        self.assertEqual(r.status_code, 200, r.content)
        return self.post(c, "passkey_auth_verify", {"purpose": "login", "credential": device.get(r.json(), **kw)})

    def assertGated(self, c, to="account:mfa_challenge"):
        r = c.get("/leads/", follow=False)
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse(to), r["Location"])

    def test_org_admin_must_enrol_and_confirm_recovery_codes(self):
        c = self.login()
        self.assertGated(c, "account:mfa_enrol")
        self.assertEqual(self.register(c, Device()).status_code, 200)
        self.assertGated(c, "account:mfa_recovery_codes")
        page = c.get(reverse("account:mfa_recovery_codes"))
        self.assertEqual(len(page.context["codes"]), 10)
        c.post(reverse("account:mfa_recovery_codes"), {"saved": "1"})
        self.assertEqual(c.get(reverse("account:security")).status_code, 200)
        self.assertEqual(c.get(reverse("platform:overview")).status_code, 403)     # MFA never grants permissions

    def test_wrong_password_cannot_enrol(self):
        self.assertEqual(self.register(self.login(), Device(), password="nope").status_code, 403)
        self.assertFalse(WebAuthnCredential.objects.exists())

    def test_password_only_session_cannot_add_a_factor_to_a_protected_account(self):
        self.enrolled()
        thief = self.login()
        self.assertEqual(self.register(thief, Device()).status_code, 403)
        r = thief.get(reverse("account:mfa_enrol"))
        self.assertIn(reverse("account:mfa_challenge"), r["Location"])
        self.assertFalse(PlatformOwnerMFA.objects.exists())
        self.assertEqual(WebAuthnCredential.objects.count(), 1)

    def test_valid_passkey_opens_the_session(self):
        _, device = self.enrolled()
        c = self.login()
        self.assertGated(c)
        self.assertEqual(self.sign_in_with(c, device).status_code, 200)
        self.assertEqual(c.get(reverse("account:security")).status_code, 200)

    def test_bad_assertions_are_rejected(self):
        _, device = self.enrolled()
        for kw in ({"tamper": True}, {"origin": "https://evil.test"}, {"rp": "evil.test"}, {"flags": 0x01}, {"flags": 0x04}):
            c = self.login()
            self.assertEqual(self.sign_in_with(c, device, **kw).status_code, 400, kw)
            self.assertGated(c)

    def test_bad_registrations_are_rejected(self):
        for kw in ({"origin": "https://evil.test"}, {"rp": "evil.test"}, {"flags": 0x41}):
            self.assertEqual(self.register(self.login(), Device(), **kw).status_code, 400, kw)
        self.assertFalse(WebAuthnCredential.objects.exists())

    def test_challenge_is_single_use_and_expires(self):
        _, device = self.enrolled()
        c = self.login()
        options = self.post(c, "passkey_auth_options", {}).json()
        self.assertEqual(self.post(c, "passkey_auth_verify", {"credential": device.get(options, tamper=True)}).status_code, 400)
        self.assertEqual(self.post(c, "passkey_auth_verify", {"credential": device.get(options)}).status_code, 400)
        options = self.post(c, "passkey_auth_options", {}).json()
        session = c.session
        data = session["gwx.webauthn.challenge"]
        data["at"] -= 301
        session["gwx.webauthn.challenge"] = data
        session.save()
        self.assertEqual(self.post(c, "passkey_auth_verify", {"credential": device.get(options)}).status_code, 400)

    def test_signature_counter_going_backwards_is_rejected(self):
        _, device = self.enrolled()
        WebAuthnCredential.objects.update(sign_count=1000)
        self.assertEqual(self.sign_in_with(self.login(), device).status_code, 400)

    def test_another_users_passkey_does_not_work(self):
        _, device = self.enrolled()
        other, _ = create_org_admin(self.org, "second", "s@example.com", "Two")
        other.set_password(PW)
        other.save()
        self.admin = other
        c, mine = self.enrolled()
        c = self.login()
        self.assertEqual(self.sign_in_with(c, device).status_code, 400)
        row = WebAuthnCredential.objects.exclude(user=other).get()
        self.assertEqual(self.enrolled_client_post_revoke(mine, row.pk), 404)

    def enrolled_client_post_revoke(self, device, pk):
        c = self.login()
        self.sign_in_with(c, device)
        return c.post(reverse("account:passkey_revoke", args=[pk])).status_code

    def test_revoked_passkey_ends_the_proof_and_last_factor_is_kept(self):
        c, _ = self.enrolled()
        pk = WebAuthnCredential.objects.get().pk
        c.post(reverse("account:passkey_revoke", args=[pk]))
        self.assertIsNone(WebAuthnCredential.objects.get().revoked_at)        # only factor: refused
        second = Device()
        self.assertEqual(self.register(c, second).status_code, 200)
        c.post(reverse("account:passkey_revoke", args=[pk]))                  # this session was proved by pk
        self.assertIsNotNone(WebAuthnCredential.objects.get(pk=pk).revoked_at)
        self.assertGated(c)

    def test_step_up_expires(self):
        c, device = self.enrolled()
        session = c.session
        session[security.SESSION_REAUTH_AT] = security.now() - 3600
        session.save()
        r = c.post(reverse("account:passkey_revoke", args=[WebAuthnCredential.objects.get().pk]))
        self.assertIn(reverse("account:reauth"), r["Location"])
        self.assertEqual(self.register(c, Device()).status_code, 403)
        self.assertEqual(self.post(c, "passkey_auth_options", {"purpose": "reauth", "password": "bad"}).status_code, 403)
        options = self.post(c, "passkey_auth_options", {"purpose": "reauth", "password": PW}).json()
        r = self.post(c, "passkey_auth_verify", {"purpose": "reauth", "credential": device.get(options), "next": "https://evil.test/"})
        self.assertEqual((r.status_code, r.json()["redirect"]), (200, "/"))
        self.assertEqual(self.register(c, Device()).status_code, 200)

    def test_remote_sign_out_of_sessions(self):
        first, device = self.enrolled()
        second = self.login()
        self.sign_in_with(second, device)
        self.assertEqual(second.get(reverse("account:security")).status_code, 200)
        first.post(reverse("account:sessions_revoke_others"))
        r = second.get(reverse("account:security"))
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("_auth_user_id", second.session)
        self.assertEqual(first.get(reverse("account:security")).status_code, 200)

    def test_cannot_revoke_someone_elses_session(self):
        c, _ = self.enrolled()
        stranger = User.objects.create_user("stranger", password=PW)
        row = UserSession.objects.create(user=stranger, sid="x" * 20)
        self.assertEqual(c.post(reverse("account:session_revoke", args=[row.pk])).status_code, 404)

    def test_events_are_logged_without_secrets(self):
        _, device = self.enrolled()
        Client().post(reverse("login"), {"username": "orgboss", "password": "Wrong-secret-1"})
        actions = set(PlatformAuditLog.objects.values_list("action", flat=True))
        self.assertTrue({"login_success", "login_failed", "passkey_registered", "mfa_enrolment_completed"} <= actions, actions)
        self.assertFalse(PlatformAuditLog.objects.filter(detail__contains="Wrong-secret").exists())

    def test_adding_a_key_ring_keeps_old_enrolments_and_rotation_works(self):
        token = mfa.encrypt_secret("JBSWY3DPEHPK3PXP")                      # SECRET_KEY-derived, as today
        PlatformOwnerMFA.objects.create(user=self.admin, secret_enc=token, is_enabled=True)
        new = Fernet.generate_key().decode()
        with override_settings(MFA_ENCRYPTION_KEYS=new):
            self.assertEqual(mfa.decrypt_secret(token), "JBSWY3DPEHPK3PXP")
            call_command("rotate_mfa_keys", "--apply", verbosity=0, stdout=__import__("io").StringIO())
            stored = PlatformOwnerMFA.objects.get().secret_enc
            self.assertEqual(Fernet(new.encode()).decrypt(stored.encode()).decode(), "JBSWY3DPEHPK3PXP")

    def test_admin_recovery_revokes_every_factor(self):
        c, _ = self.enrolled()
        call_command("platform_owner_mfa_reset", "orgboss", "--allow-non-owner", "--yes", "--verified-by", "x", "--ticket", "T1",
                     "--reason", "lost", stdout=__import__("io").StringIO())
        self.assertFalse(WebAuthnCredential.objects.filter(revoked_at__isnull=True).exists())
        self.assertGated(self.login(), "account:mfa_enrol")

    def test_passkeys_are_off_when_not_configured(self):
        with override_settings(WEBAUTHN_RP_ID="", WEBAUTHN_ALLOWED_ORIGINS="", DEBUG=False):
            self.assertEqual(self.register(self.login(), Device()).status_code, 400)

    def test_owner_still_needs_a_factor(self):
        owner = User.objects.create_user("boss", password=PW, is_superuser=True)
        PlatformOwner.objects.create(user=owner)
        c = Client()
        c.force_login(owner)
        r = c.get(reverse("platform:overview"))
        self.assertIn(reverse("platform:mfa_enrol"), r["Location"])
