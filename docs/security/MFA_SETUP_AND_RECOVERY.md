# Platform Owner MFA: setup and recovery guide

Applies to the **Platform Owner** only. Organisation users (Organisation Admins, staff) are never asked for Platform Owner MFA.

## What is implemented
| Item | Behaviour |
|---|---|
| Factor | TOTP (RFC 6238, 6 digits, 30 s) in any authenticator app. Works with no passkey, no SMS, no third party |
| Enrolment | Forced after the first password sign-in while `PLATFORM_OWNER_MFA_REQUIRED=1` (default). QR code is an inline SVG made on the server (nothing is sent to an external QR service); the same secret is shown as a manual key. Enrolment needs the **password again** plus a valid first code |
| Secret storage | Fernet-encrypted in `tenancy_platformownermfa.secret_enc`. Never logged, never shown again after enrolment. Key = `MFA_ENCRYPTION_KEYS` (comma-separated, newest first; rotation supported) or, if unset, derived from `SECRET_KEY` |
| Recovery codes | 10 single-use codes (`XXXXX-XXXXX`) shown **once**. Only salted hashes are stored. A used code is claimed with a conditional UPDATE, so two simultaneous submissions cannot both succeed |
| Challenge | Every password sign-in of an owner is followed by the MFA challenge. Until it is passed, **every** URL (console, Django admin, workspace, JSON/XHR) is refused: HTML gets a redirect to the challenge, JSON/XHR gets `403 {"error":"mfa_required"}` |
| Replay | An accepted TOTP time-step can never be accepted again (`last_used_step`) |
| Rate limit | 5 wrong codes per owner / 10 minutes then a progressive lock (1, 5, 15, 30, 60 min); 20 per IP. Applies to TOTP, recovery codes, re-authentication and enrolment. See `LOGIN_SECURITY.md` |
| Session | Session key is rotated after password sign-in and again after MFA. The session is stamped with the factor's random *generation*; reset/disable/re-enrol changes it, so every older session stops working immediately |
| Audit (`PlatformAuditLog`) | `mfa_enrolled`, `mfa_verified`, `mfa_failed`, `mfa_locked`, `mfa_attempt_while_locked`, `mfa_recovery_code_used`, `mfa_recovery_regenerated`, `mfa_disabled`, `mfa_disable_refused`, `mfa_reset_admin`, `owner_login`, `owner_login_failed`, `owner_logout`, `reauth_ok`, `reauth_required` |

## First-time setup (owner)
1. Deploy with `PLATFORM_OWNER_MFA_REQUIRED=1` (default). Optionally set `MFA_ENCRYPTION_KEYS` (see below) **before** anyone enrols.
2. Sign in at `/login/` with the owner password. You are taken to **Set up two-step verification**.
3. Scan the QR code (or type the key), enter your password and the current 6-digit code.
4. Save the 10 recovery codes in a password manager or print them. They are never shown again.

Generate a dedicated key (optional but recommended):
```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# put the output in MFA_ENCRYPTION_KEYS (Render: Environment). To rotate: MFA_ENCRYPTION_KEYS=<new>,<old>
```
Without a dedicated key the key is derived from `SECRET_KEY`: rotating `SECRET_KEY` would then make existing enrolments undecryptable (recover with the reset below).

## Lost phone, recovery codes still available
Sign in, choose **Lost your phone? Use a recovery code**, enter one code. Then open **Account Security** and generate a new set (needs password + a working authenticator code, so first enrol the new phone through the reset below if the old authenticator is gone).

## Lost phone AND recovery codes: administrative reset (not available from the web)
Requires shell access to the deployment **and** out-of-band identity verification, both recorded:
```powershell
python manage.py platform_owner_mfa_reset <owner-username> --verified-by "<who verified, and how>" --ticket "<reference>" --reason "<why>" --yes
```
Effect: the authenticator and recovery codes are deleted, **all** the owner's sessions are destroyed, sign-in throttle counter for MFA cleared, an audit event `mfa_reset_admin` (operator, verifier, ticket, reason) is written. At the next sign-in the owner must enrol a new authenticator. The command refuses non-owners and unknown users with the same message. Suggested verification: a live video call plus a government ID matched against records, performed by someone other than the person running the command.

## Turning MFA off
Not possible in the app while `PLATFORM_OWNER_MFA_REQUIRED=1` (the attempt is refused and audited). The supported path to a new authenticator is the reset above followed by re-enrolment. On a deployment that sets `PLATFORM_OWNER_MFA_REQUIRED=0`, an enrolled owner can still turn it off with password + code; an enrolled owner is always challenged.

## Passkeys / WebAuthn: status
**Not implemented in this pass.** Feasibility: yes. The stack (Django 5.2, HTTPS on Render, a custom auth backend) supports WebAuthn through a maintained library such as `webauthn` (py_webauthn); it needs a stable relying-party id (the production hostname), a credential table, and a registration/assertion UI. It was left out so that TOTP is complete and independent. When added, passkeys should be an **additional** factor option behind the same MFA gate (`tenancy/owner_security.py`), never a replacement that removes the TOTP fallback.

## Known limits (honest)
- The stricter owner thresholds apply to identifiers that match an active Platform Owner. A patient attacker could infer "this account is an owner" by counting failures before a lock (the message is identical). The impact is low and is the price of protecting the highest-value account more tightly.
- TOTP is phishable by a real-time relay; passkeys (above) are the remedy.
- The sandbox verification used the Django test client, not a physical authenticator app. The codes are standard RFC 6238 (`pyotp`), so any compliant app works; confirm once with your real phone (checklist section 4).
