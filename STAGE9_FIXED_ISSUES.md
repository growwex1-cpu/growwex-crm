# Stage 9 — Fixed Issues

| # | Severity | Defect | Fix | Regression test |
|---|---|---|---|---|
| 1 | Critical | "Forgot password" returned 500 for a real account (and so revealed which emails exist) | organisation derived from the account | `tests_stage9` |
| 2 | Critical | Set-password (demo activation) and email-verification links ran without an organisation | organisation derived from the hashed token; tokens filed under the account's organisation | `tests_stage9` |
| 3 | High | Super Admin without organisation: 500 on CRM pages | working `process_exception` handler (the old `try/except` never ran) | `tests_stage9` |
| 4 | High | `/register/` returned 500 | redirect to sign-in with a message | `tests_stage9` |
| 5 | High | Pillow 12.3 known vulnerabilities (version was capped below 13) | `Pillow>=13,<14` (needs Python 3.11+) | full suite |
| 6 | Medium | 5 tests silently never ran (duplicate class name) | renamed and updated | they are the tests |
| 7 | Low | `.env.example`, `render.yaml.example` said `SECRET_KEY`; the app reads `DJANGO_SECRET_KEY` | corrected | — |
| 8 | Low | No way to enable HSTS | `SECURE_HSTS_SECONDS`, default 0 (no change unless set) | `check` |
| 9 | Low | Dead template `templates/organisation/dashboard.html` with URLs that do not exist | removed (no view used it) | template check |

Defects 1 and 4 were reproduced on the originally uploaded `growwex-crm-coupons.zip`, so they are older than the stages.
If production runs that code, "Forgot password" is broken there too.

One file was added to the platform-scope allow-list (`crm/auth_tokens.py`): it reads only the organisation id of one
hashed token. No permission or security rule was loosened. No database migration.
