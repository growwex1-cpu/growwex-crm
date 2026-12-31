# Stage 10 — Test Report (actually executed)
| Check | Status | Result |
|---|---|---|
| Django suite, SQLite | PASS | 2265 / 2265 (2244 existing + 21 new); no existing test changed |
| Django suite, PostgreSQL 16 | PASS | 2265 / 2265 |
| `check`, `makemigrations --check` | PASS | |
| `check --deploy` (HSTS set) | 2 warnings | W005, W021 (opt-in) |
| Standalone tests and search parity | PASS | |
| JavaScript syntax | PASS | 22 files |
| Templates, URL names, static references | PASS | 149 templates, 315 names |
| `collectstatic`, tenancy guard | PASS | |
| Live route sweep, 245 routes, 6 account types | PASS | 0 findings (500s, cross-organisation data, Platform access) |
| Chromium, CSP enforced | PASS | 42 pages, passkey enrol/login (virtual authenticator), recovery code and its reuse refused, invoice create/payment/PDF, invitation, Quick Add; 0 violations, 0 JS errors |
| Chromium, 320–1920 px, new and changed pages | PASS | no page overflow |
| `pip-audit` (runtime requirements) | 1 advisory | Pillow, no fix available |
| Real biometrics, Android app, iOS Safari, Firefox | BLOCKED | no devices / app not supplied |
| SMTP, n8n, Razorpay, UPI payment | BLOCKED | no credentials |
| Production, Render, your database | NOT TESTED | as instructed |
| Concurrent invoice numbering under load | NOT TESTED | protected by a row lock |
The browser run was made before the last two cosmetic changes (PDF spacing, checkbox alignment).
