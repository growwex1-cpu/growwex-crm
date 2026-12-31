# Phase 2 hardening: Django test report

Branch `feature/phase2-final-verification`. Test settings: `kota_money.settings_test` (SQLite, fast test hasher). Only runs that actually executed are listed.

## Complete suite (SQLite): 2,103 tests, 0 failures, 0 errors
Run as 8 sequential chunks (one CPU core; each chunk is one `manage.py test <modules>` call):

| Chunk | Tests | Result |
|---|---|---|
| 0 | 281 | OK |
| 1 | 275 | OK |
| 2 | 254 | OK |
| 3 | 279 | OK |
| 4 | 234 | OK |
| 5 | 264 | OK |
| 6 | 303 | OK |
| 7 | 213 | OK |
`makemigrations --check --dry-run`: **No changes detected**. `manage.py check`: no issues.

## Synthetic PostgreSQL (embedded server, throw-away database `gwx_synthetic_rehearsal`; never production)
- `migrate` from empty to latest: OK. `makemigrations --check`: no drift.
- Reverse `migrate tenancy 0004` then forward again, with synthetic user/lead/org/MFA/throttle rows present: new tables dropped and recreated, **users/leads/organisations unchanged**; reversal discards only MFA and throttle rows (by design). Migration `0006` emits no SQL.
- Full suite on PostgreSQL, 8 chunks each on a fresh test database: chunks 0-3 and 5-7 OK. Chunk 4 had **1 failure**: `test_postgres_only_statistics_are_empty_elsewhere` assumed a non-PostgreSQL database; made vendor-aware (asserts real statistics on PostgreSQL), then that test class passed on PostgreSQL and SQLite. **Chunk 4 was not re-run in full on PostgreSQL after that fix.**
- PostgreSQL found one real bug SQLite hid (audit `ip` column is `inet`; fixed, regression tests added).
- Caveat: an earlier PostgreSQL run with `--keepdb` showed spurious failures (state kept between runs); they disappeared on fresh databases, so `--keepdb` must not be used for the full suite.
- `crm 0034` and `engage 0004` exist in the repo and were applied only to this synthetic database. They were **not** applied to any production or customer database. The `organization_id NOT NULL` migration is still deferred.

## New / changed security tests (all passing)
| Module | Tests | Covers |
|---|---|---|
| `tenancy/tests_owner_security.py` | 61 | MFA enrolment, secret encrypted, recovery codes hashed and shown once, challenge after password, session rotation, TOTP replay, recovery-code single use, MFA brute force + lock expiry + escalation, bypass attempts (every route, JSON/XHR, force_login, forged markers, org admin), admin reset, login throttling on `/login/` and `/admin/login/`, IP/account/owner scopes, credential stuffing, shared-IP tolerance, lockout cap, spoofed X-Forwarded-For, idle/absolute expiry, config clamping, logout invalidation, step-up re-auth, workspace switching audit, cross-tenant and suspension after login, audit robustness |
| `tenancy/tests_api_keys.py` | 20 | key isolation, legacy compatibility (`KM-` ids), kill-switch, usage marker, migration command, per-organisation ack keys |
| `tenancy/tests_storage.py` | 14 | key rules, local default unchanged, S3 round trip (moto), tenant isolation, forged rows, logos, dry-run migration |
| `crm/tests_pagination_universal.py` | 24 | see `UNIVERSAL_PAGINATION_TEST_REPORT.md` |
| `tenancy/tests_platform.py` | +1 | every platform listing ignores page-size parameters |

## The 32 tests that already failed on baseline `7eee232`
| # | Test(s) | Root cause | Kind | Correction | Result |
|---|---|---|---|---|---|
| 1 | engage `AccessTests.test_permission_alone_opens_the_workspace` | `/engage/design-system/` crashed (KeyError in `breadcrumbs_for`) | **Real defect** | `breadcrumbs_for` tolerates pages without a section | Pass |
| 2-11 | `tests_error_pages` (10) | Multi-line `{# #}` comment in the 503/500 template is invalid Django; template raised and fell back to plain text | **Real defect** (production error pages) | Use `{% comment %}` | Pass (19/19) |
| 12-14 | `tests_staff_credentials` (3) | `act()` swallowed `follow=True` into POST data; stale cached user instance; form posted role pk instead of role key | Test bugs | Fixed tests | Pass |
| 15 | `tests_auth_email_regression ...profile` | Code comment matched the test's regex | Test/comment | Reworded comment | Pass |
| 16 | `tests_requirements_upgrade ...records_the_tab` | Inline sync to unresolvable test host pushes retry into the future | Outdated test setup | `CRM_LEAD_SYNC_INLINE_CREATE=False` for that test | Pass |
| 17 | `tests_navigation` section order | "Requirements & Form Fields" added later | Outdated expectation | Updated list | Pass |
| 18 | `tests_roles_permissions` export | Export is streamed | Outdated expectation | Join streamed chunks | Pass |
| 19 | `tests_performance` filter next URL | Test asked `per_page=5`; code clamps to 10 (now fixed at 10) | Outdated expectation | Rewritten for fixed 10 | Pass |
| 20-22 | `tests_automation_api` (3) | Helper created due leads without `followup_status=pending` | Outdated helper | Fixed helper | Pass |
| 23-24 | `tests_exclusive_super_admin` (2) | m2m `add()`/`delete()` use `atomic(savepoint=False)`; a refusal breaks the test transaction | Test artifact | Savepoint per blocked call | Pass |
| 25 | `tests_hardening_ops` mitigation audit | Several mitigations now audited | Outdated expectation | Select the audited action | Pass |
| 26 | `tests_hardening_ops` pass-through | `X-Request-ID` now also set by `RequestContextMiddleware` | Outdated expectation | Assert on `OpsMiddleware` itself | Pass |
| 27 | `tests_reliability` db-down fail-safe | `shared.add`/`incr_window` called `_model()` outside `try` | **Real defect** (fail-safe) | Moved inside `try` | Pass |
| 28 | `tests_reliability` jitter | Breaker opened after 12 failures, changing delays | Test setup | Breaker/budget off for that test | Pass |
| 29-32 | engage dashboard (4) | New users start on Sales Executive (has `contacts_view`); WhatsApp module now AVAILABLE so chart state is `not_connected` | Outdated expectations | Member on empty role; chart expectation follows module status | Pass |

Real production defects among them: **#1, #2-11, #27**. No test was deleted, skipped or marked expected-failure. Additional page-size test updates (25/50 -> 10) were required by item 5 and are listed in the pagination report.
