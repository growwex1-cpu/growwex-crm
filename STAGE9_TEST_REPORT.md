# Stage 9 — Test Report (actually executed)

| Check | Status | Result |
|---|---|---|
| Python compile | PASS | |
| `manage.py check` | PASS | 0 issues |
| `check --deploy` | 1 warning | W004 (HSTS off by default) |
| `makemigrations --check` | PASS | no changes |
| Django suite, SQLite (`crm engage tenancy`) | PASS | 2244 / 2244 |
| Django suite, PostgreSQL 16 | PASS | 2244 / 2244 |
| Standalone tests | PASS | 32 + 5 + 13 + 13, plus JS/Python search parity |
| JavaScript syntax | PASS | 20 files |
| Templates, URL names, static references | PASS | 140 templates, 298 URL names, 0 problems |
| `collectstatic` (production settings) | PASS | |
| Tenancy guard | PASS | |
| Live route sweep, before fixes | FAIL | 149 findings |
| Live route sweep, after fixes | PASS | 0 findings |
| Live: demo request → approval (with TOTP step-up) → set password → new admin login | PASS | activation link taken from the owner's screen; SMTP not configured |
| Browser, 52 pages x 8 widths (as Super Admin) | PASS | no error status, page overflow or JS error |
| Browser, Quick Add lead and contact at 390 and 1440 px | PASS | |
| Real n8n, Google Sheets, WhatsApp, Razorpay, SMTP | BLOCKED | no credentials |
| Real phones, iOS Safari, Firefox, Windows Hello, screen reader | BLOCKED | no devices |
| Load / concurrency testing | NOT TESTED | |

## The "103 unexecuted tests"
That figure is from the older `docs/FINAL_VERIFICATION_REPORT.md`. Test discovery was checked against the source:
those files are part of the suite and ran above. Separately, **5 tests had never run** because two classes in
`tenancy/tests_platform.py` had the same name and the second replaced the first.

## Changes made to those 5 tests (they failed once they could run)
The class was renamed `OrgAdminDashboardApiKeyTests`, then updated to the current app:
- URL names `org_dashboard`, `org_api_key_issue`, `org_api_key_revoke` → `orgadmin:...`
- context key `limit` → `users_limit`
- revoke no longer takes a key id, so the cross-organisation test now posts the other key's id in the body, expects the
  normal redirect (302 instead of 404) and still asserts the other organisation's key is **not** revoked.
No other existing test was changed.

Count: 2233 (Stage 8) + 5 previously hidden + 6 new = 2244.
