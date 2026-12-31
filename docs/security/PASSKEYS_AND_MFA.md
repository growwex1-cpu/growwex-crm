# Passkeys and two-step verification

## Who needs a second factor
Platform Owners (`PLATFORM_OWNER_MFA_REQUIRED=1`), organisation admins (`ORG_ADMIN_MFA_REQUIRED=1`), staff only if
`STAFF_MFA_REQUIRED=1`. Anyone who enrols a factor is always asked for it.

## Environment
| Variable | Local development | Production |
|---|---|---|
| `WEBAUTHN_RP_ID` | `localhost` | your bare domain, e.g. `crm.example.com` |
| `WEBAUTHN_ALLOWED_ORIGINS` | `http://localhost:8000` | `https://crm.example.com` (comma-separated if several) |
| `WEBAUTHN_RP_NAME` | optional | optional |
| `MFA_ENCRYPTION_KEYS` | optional | Fernet key(s), newest first |
| `AUTH_THROTTLE_TRUSTED_PROXIES` | 0 | 1 behind one proxy (Render) |

Passkeys are OFF if RP ID / origins are unset (except `DEBUG`, which assumes localhost:8000).
Open the app as `http://localhost:8000`, not `127.0.0.1`. Passkeys made on localhost do not work in production.
Changing the RP ID later makes every passkey unusable; users then need a recovery code or authenticator app.
Production needs HTTPS. CSRF protection and secure cookies are already on in `settings.py`; ALLOWED_HOSTS and
CSRF_TRUSTED_ORIGINS are still hardcoded there and must be edited for a new domain.

## Encryption key rotation
1. Generate: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
2. Put it FIRST in `MFA_ENCRYPTION_KEYS` (keep older keys after it) and restart.
3. `python manage.py rotate_mfa_keys`, then `--apply`.
4. Only then remove old keys. The SECRET_KEY-derived key stays readable while SECRET_KEY is unchanged.

## Lost device
Use another factor or a recovery code. If everything is lost, verify identity out-of-band, then from a server shell:
`python manage.py platform_owner_mfa_reset <user> --verified-by "..." --ticket "..." --reason "..." --yes`
(add `--allow-non-owner` for organisation admins and staff). Organisation admins have no web reset.
