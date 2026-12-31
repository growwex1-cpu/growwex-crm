# Stage 9 — QA Report

**Baseline:** `growwex-crm-stage8.zip` (Stage 8 build from this project; no separate upload was received).

**Verdict:** confirmed defects are fixed and all automated suites pass, but this is **not 100% complete**: real devices,
real third-party services and production are untested, and `db.sqlite3` is still in the GitHub history.

## How it was audited
- Every route (228) requested on a live server as anonymous, staff, organisation admin, Super Admin, a user without
  organisation and a Super Admin without organisation (GET; POST with empty data except as Super Admin), with a second
  organisation's records planted to detect leaks.
- Full Django suite on SQLite and PostgreSQL 16; 52 pages in Chromium at 320, 375, 390, 430, 768, 1024, 1440, 1920 px.
- Static checks: templates, URL names, static files, JavaScript syntax, dependencies (pip-audit), tenancy guard.

## Why earlier stages missed the worst bugs
The test runner puts every test inside the Growwex organisation. Anonymous pages have no organisation in real life,
so they crashed on a server while their tests passed. New tests switch that default off (`tenancy_no_default_org`).

## Findings by area
| Area | Result |
|---|---|
| Super Admin / Platform access | No leak found: other roles never got a Platform page |
| Organisation isolation | No other-organisation data returned to staff or admin in the sweep; isolation tests pass |
| Password reset, email verification, activation links | **Broken** (crash). Fixed |
| Self-registration | **Crashed**. Now redirects with a message |
| Accounts without organisation | **147 route/method crashes** for such a Super Admin. Fixed |
| Quick Add / duplicate buttons | Only Quick Add and the contact page's "Convert to lead" link to the create forms |
| Pagination | One server-side page size of 10; no request parameter changes it |
| UI | No gradients; no page overflow or overlap found at the tested widths |
| Invoice Generator | **Not present in the code** (nothing to test) |
| AI Studio | Engage AI has Dashboard and WhatsApp Cloud API; other studio modules are "Soon" placeholders |

## Open risks
1. **Critical:** `db.sqlite3` (password hashes, sessions) is in the pushed Git history (Stage 2).
2. HSTS is off until `SECURE_HSTS_SECONDS` is set. No Content-Security-Policy.
3. Paired calling phones use tokens: MFA and session sign-out do not apply to them.
4. "Allow public self-registration" in Settings has no effect in multi-organisation mode. Decide: remove the toggle, or
   design per-organisation invite links.
5. `ALLOWED_HOSTS` / `CSRF_TRUSTED_ORIGINS` are hardcoded to the Render host.
6. One Pillow advisory (CVE-2026-137940, `ImageMath` divide/modulo) has no fixed release; the app does not use `ImageMath`.
   `pypdf` (development requirements only) has three advisories.
7. Contact/lead models have no alternate-number field.
