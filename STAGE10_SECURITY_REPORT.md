# Stage 10 — Security Report

## URGENT: your GitHub repository is public and serves the database
Verified on 27 Dec 2026 with an anonymous clone: `graduall113/kota-money-crm`, branch `main`, contains `db.sqlite3`
(password hashes, sessions, staff profiles, a lead). Nothing was changed or pushed.
**Do today:** make the repository private, then follow `STAGE10_GITHUB_REMEDIATION_GUIDE.md`.

## Super Admin account
| Requirement | Status |
|---|---|
| TOTP, recovery codes (single use), passkeys (Windows Hello / Android through WebAuthn), authenticator fallback | Already built in Stage 4; re-tested |
| Registered devices: list, rename, revoke | Registered passkeys **are** the trusted devices. There is no "remember this device and skip the second step"; that would weaken MFA |
| Sessions: list, revoke, automatic expiry (30 min idle / 8 h) | Present; expiry tested |
| Re-authentication for sensitive actions | Extended to invoices, receipts, invoice bank details, staff invitations, organisation API keys |
| No second Super Admin account created | Confirmed |
Biometrics stay on the device; no fingerprint or face data is received or stored. **Real hardware was not tested.**
Not covered by step-up: switching into another organisation's workspace.

## HTTP security
| Setting | Default | Meaning |
|---|---|---|
| `CSP_MODE` | `report-only` | Set `enforce` after one quiet day on production. Tested in enforce mode: 0 violations |
| `CSP_EXTRA` | empty | e.g. `connect-src https://api.example.com` |
| `SECURE_HSTS_SECONDS` | `0` | Start with 3600 |
| `SECURE_HSTS_INCLUDE_SUBDOMAINS`, `SECURE_HSTS_PRELOAD` | `0` | Only if every subdomain is HTTPS (hence deploy warnings W005/W021) |
| `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS` | current Render host | comma-separated; `RENDER_EXTERNAL_HOSTNAME` is added automatically |
| `SECURE_SSL_REDIRECT`, `SESSION_COOKIE_SECURE`, `CSRF_COOKIE_SECURE` | on | set `0` only for local plain-HTTP work |
CSP still allows inline `style` attributes. No violation reporting endpoint is configured.

## Calling phones
- "Revoke token" permanently disconnects a phone (re-pair needed). The old disable/enable switch still works.
- New pairings expire after `CALL_DEVICE_TOKEN_DAYS` (180). Phones paired earlier have **no expiry** until re-paired.
- `POST /api/calling/token/rotate/` (Bearer token) issues a new token; the old one works 10 more minutes.
- **The Android app is not in this code base and does not call rotate yet**, so new pairings must be re-paired after expiry
  unless you add it (or set the variable to 0).
- Wrong pairing codes: 20 per 10 minutes per address. The counter uses Django's cache, so it is per server process.

## Registration
Public sign-up stays closed and the dead toggle is gone. Organisation admins invite staff at `/organisation/invitations/`
(single use, 3 days, only the hash stored, staff role only, user limit enforced). Demo approval remains Super Admin only.
Without SMTP the admin copies the link; no e-mail is sent.

## Still open
1. Public repository / Git history (above).
2. Three production n8n URLs are written in `settings.py` and are public. Assume they are known: create new webhook paths,
   set them as environment variables and add authentication in n8n. The code defaults were not changed, so nothing breaks.
3. Pillow CVE-2026-137940 has no fixed release; the app does not use the affected `ImageMath` operation.
4. No independent penetration test or load test.
