# Phase 3 — test execution report

Environment: Linux sandbox, Python 3.12, Django (project pins), SQLite test database, OpenJDK 21, Kotlin 2.0.20 compiler (conda-forge). **No Android SDK / Gradle / device.**
Every line below was actually executed; items not executed are listed at the end.

## CRM
| Check | Result |
|---|---|
| `manage.py check` | passes (only the pre-existing "no Platform Owner" warning of an empty test DB) |
| `makemigrations --check --dry-run` | No changes detected |
| Migration `crm/0035_smart_calling` | applied, unapplied (`migrate crm 0034`) and re-applied OK on a scratch DB |
| `scripts/tenancy/guard_forbidden_patterns.py` | tenancy guard: OK |
| **Full suite** `manage.py test` | **2172 tests, OK** (baseline before Phase 3: 2153 + 5 failing/erroring in this environment because `moto` was not installed; installed for the final run) |
| Phase 3 modules | `crm.tests_smartcalls` (59 tests), `crm.tests_smartcalls_isolation` (4), `crm.tests_branding` (6) |

Covered: Call/WhatsApp link building and attempt recording (WhatsApp stays "chat opened", no CallRecord invented), number lookup (lead/contact/unknown, other staff never leaked, `reference_by` grants nothing, privileged numbers unknown, newest-lead tie-break, completed/terminal follow-ups excluded, number not echoed, no numbers in logs), auth 401 / revoked device, rate limit 429 + `Retry-After`, event idempotency and attempt-to-call linking, v2 sync contract unchanged + re-sync adds nothing + linking failure never fails a sync, consent (version, idempotent, withdrawal blocks uploads, audit), recording upload (encrypted at rest, idempotent, refusals, size/type/checksum/ownership), AI pipeline with mocked providers (summary + one timeline entry, re-run/re-sync no duplicates, back-off then failure, permanent error, bad model output never stored, no key → skipped, AI off → skipped, no source → no invented summary, stale job recovery, phone number not sent to provider, OpenAI-compatible path), summary correction keeps the original, call-history card/filters/pagination/AI label, playback (owner, Range, audit, other staff/anonymous blocked, admin allowed, peers see summary but no player), deletion, transcript permissions, manual summary labelled "Written by staff", follow-up stays pending, retention purge, settings page admin-only, commands, **cross-organisation isolation** (same number in two orgs; lookups, call-status, recording metadata/playback/transcript/history/delete/attempt), branding checks.
Existing guards that caught real issues during development and were satisfied **without weakening them**: `WorkPerBatchIsBounded` (query-count bound → per-call extras moved to a side table so `CallRecord` bulk-insert shape is unchanged) and the route-classification inventory (new routes registered in `crm/ops/workload.py`).

## Android
| Check | Result |
|---|---|
| JVM unit tests via `verification/run_jvm_tests.sh` (real kotlinc 2.0.20 + JUnit 4.13.2 + real org.json) | **67 tests OK** (46 existing sync/engine/health/prefs tests + 21 new: caller card/format, follow-up parsing, API status classification & bodies, recording capability, consent logic, caller-ID capability, dedupe) |
| `verification/check_compat_and_branding.py` | OK (applicationId/namespace and store names unchanged; no customer-facing "Kota Money"; icon resources present) |
| Type-check of all main sources against an API-23 jar + stubs | only errors are references to API 24–34 classes in the new/changed files; no logic/type errors in the others. **Not equivalent to a real compile.** |

## NOT executed
Gradle unit tests (`testDebugUnitTest`), Android lint, **debug APK build, release APK build**, any emulator/device run (call screening, notifications, outgoing detection, file picker, recording upload), live AI/STT calls, Postgres run of the Phase 3 migration, load test of the new endpoints. The GitHub Actions workflow is provided to run the Gradle steps.
