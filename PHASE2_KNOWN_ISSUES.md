# PHASE 2 KNOWN ISSUES (updated after hardening closure)

Release status: **NOT RELEASE READY**. Resolved items are kept for history.

## A. Resolved in the hardening closure
| Was | Now |
|---|---|
| 32 tests failing on the baseline | All pass; table in `docs/reports/PHASE2_DJANGO_TEST_REPORT.md` |
| Ordinary web login had no rate limiting | Per-IP/account/pair progressive, expiring locks in the auth backend; generic messages; audit |
| Platform Owner had password-only access | TOTP MFA required (env `PLATFORM_OWNER_MFA_REQUIRED`, default on), recovery codes, rate-limited, audited, admin-only reset |
| Platform Owner session had no policy | Idle + absolute limits, rotation, step-up re-auth, audited workspace switching |
| Old CRM grids used 50 per page, up to 200 | Backend-fixed 10 everywhere listed in the pagination report |
| Logos/imports only on ephemeral local disk | Optional S3-compatible private storage with tenant prefixes (default still local; nothing migrated) |
| Shared `N8N_API_KEY` had no retirement path | Tracking + kill-switch + migration command + guide (key untouched) |
| n8n ack keys shared one global namespace across organisations | Namespaced per organisation (Growwex keeps plain keys) |
| 503/500 pages rendered as plain text | Template fixed |
| `/engage/design-system/` returned 500 | Fixed |
| Audit write could crash on PostgreSQL (`inet`) | Fixed with validation + savepoint |

## B. Open: need an owner decision or external action
1. **Real production-copy PostgreSQL rehearsal** (the synthetic one is not a substitute). Keep `crm 0034` / `engage 0004` unapplied in production until it passes and is approved. `organization_id NOT NULL` stays deferred.
2. **Human UI sign-off** (checklist section 4), now also covering: MFA enrolment with a real authenticator, the rebuilt Follow-ups page, pagers on all screens, lazy-panel pagers.
3. **Production configuration:** set `AUTH_THROTTLE_TRUSTED_PROXIES=1` on Render; optionally `MFA_ENCRYPTION_KEYS`; consider a persistent bucket and approve the storage migration; decide when to set `N8N_LEGACY_KEY_ENABLED=0`.
4. **First Platform Owner enrolment** will be forced on next sign-in after deployment; the owner needs a phone with an authenticator app and a safe place for recovery codes.
5. Owner decision: organisation-scoped usernames/e-mails (assessed, **not implemented**; see `docs/security/IDENTITY_SCOPING_ASSESSMENT.md`).
6. Passkeys: feasible, not built (TOTP is independent).

## C. Open: technical, documented, not fixed
- Pagination residuals: nested requirement/field rows under a category, per-record attendance event list, fixed-category tables in `reports.html`, dashboard widgets (<=10 by design), n8n machine endpoints (intentionally unpaginated).
- Legacy WhatsApp single-org fallback usage is **not recorded**, so "safe to disable" cannot be proven from logs yet (procedure in `docs/operations/WHATSAPP_ROUTING.md` uses staging).
- S3 path tested only against a mocked S3 (moto); import files are downloaded to a temp file for processing. No live bucket test.
- An attacker can keep a known account in short, expiring locks (inherent to account lockout); owner has `auth_throttle_clear`. Owner accounts have stricter limits, which very weakly reveals that an identifier is an owner.
- Password-reset requests and device-pairing endpoints keep their previous protections (not changed here).
- Full suite on PostgreSQL: chunk 4 not re-run as a whole after the vendor-aware test fix.
- Usernames/e-mails remain globally unique; one organisation can learn an address exists elsewhere (low impact).
- Items carried over from the previous report that were not in scope this pass: unrelated cosmetic/known limitations listed in the earlier report below.

---
## Previous known issues (history)
# Phase 2: known issues and open decisions

Each item: **what**, **risk**, **who decides / what is needed**. Nothing here was hidden to make a test pass.

## A. Release blockers (must be closed before production)
| # | Item | Why it blocks | Needed from you |
|---|---|---|---|
| A1 | **No rehearsal on a restored copy of the real production database** | Real data shape, size and PostgreSQL version were not available to me | Restore a backup into a SEPARATE database and run the checklist commands (`PHASE2_RELEASE_CHECKLIST.md` section 3); send the output |
| A2 | **`crm 0034` / `engage 0004` (global unique -> per-organisation unique) not approved** | It is the only non-additive schema change. It relaxes uniqueness; nothing is deleted. Its reverse fails loudly once two organisations share a value | Explicit approval, or tell me to defer it (Phase 2 works with the global uniques left in place only for a single organisation: a second organisation then cannot hold the same Role key / Setting key etc., so it cannot go live without it) |
| A3 | **32 pre-existing failing tests** | They fail on the original commit too. Nothing in Phase 2 depends on them, but a clean suite is a safer release gate | Decide: fix now, or accept the list. They are: `tests_exclusive_super_admin` 2, `tests_roles_permissions` 1, `tests_navigation` 1, `tests_hardening_ops` 2, `tests_reliability` 2, `tests_automation_api` 3, `engage.tests` 1, `engage.tests_dashboard` 4, and 16 across `tests_error_pages`, `tests_staff_credentials`, `tests_requirements_upgrade`, `tests_auth_email_regression`, `tests_performance` |
| A4 | **Human UI sign-off** | I verified with headless Chromium only | Open the UI on your devices (checklist section 4) |

## B. Security gaps that are real but outside the approved scope (recommended before release)
| # | Item | Risk | Suggestion |
|---|---|---|---|
| B1 | **No MFA / passkey for the Platform Owner** | The Platform Owner can see and open every organisation; a stolen password is a platform compromise | Implement TOTP or passkeys as a separate, approved task; until then use a long unique password and restrict who knows the account |
| B2 | **No rate limiting / lockout on the web login** | Password guessing is not throttled (only attendance endpoints are) | Add per-IP / per-account throttling |
| B3 | `organization_id` is still NULLABLE | A row created by a code path that bypasses the model (raw SQL, `bulk_create` in platform scope) could have no organisation; per-organisation unique constraints do not cover NULL organisations | Step F (NOT NULL) after the production-copy rehearsal proves zero NULLs; needs its own approval |
| B4 | Usernames and e-mail addresses are unique across the WHOLE platform (v1 rule) | An organisation admin can learn that an e-mail is used elsewhere (validation message) | Scope to organisation later (needs a login redesign) |
| B5 | WhatsApp legacy fallback still exists | Narrow (section 5 of the re-audit) and switchable off | Set `ENGAGE_LEGACY_SINGLE_ORG_ROUTING=0` as soon as every organisation has its phone number saved; it also ends by itself when a second organisation configures WhatsApp |
| B6 | Session lifetime / idle timeout for the Platform Owner not tightened | Longer exposure of an owner session | Decide a policy |

## C. Functional limits (by design in Phase 2)
| # | Item | Note |
|---|---|---|
| C1 | **Pagination**: every NEW Phase 2 listing (organisations, users, subscriptions, packages, payments, activity, organisation users) is limited to 10 rows by the backend and ignores client page-size parameters (browser-verified). The EXISTING CRM data grids (leads, contacts, follow-ups, staff attendance, audit log) keep their current behaviour (default 50 per page, user-selectable up to 200 through `filters.paginate`). | Your rule says every listing must show at most 10 records. Changing the existing CRM grids would change established workflows and several existing tests. **Decision needed:** apply 10 to the CRM grids as well? It is a small change (one function) but a visible product change |
| C2 | ERP does not exist in this repository; "ERP" is only a package flag. Engage is gated by package (`/engage/` returns 403 without the Engage product); CRM is the base product. Package `module_permissions` keys are stored but not enforced module by module | Phase 3+ |
| C3 | Payments page shows billing state derived from subscriptions only; no gateway, no live payment | By instruction |
| C4 | Branding in the CRM sidebar is still the Growwex brand for every organisation; the organisation logo is stored and served by an access-checked view but not yet shown in the CRM header | Cosmetic, later |
| C5 | Organisation logo files are written to `MEDIA_ROOT`. On Render's ephemeral disk they are lost on redeploy | Use persistent storage or object storage before relying on logos |
| C6 | Import uploads are written under `import_uploads/org_<id>/` on local disk (existing behaviour); same ephemeral-disk caveat | Existing behaviour |
| C7 | One active membership per user: a user cannot belong to two organisations (v1) | Multi-organisation users are a later design |
| C8 | The legacy `N8N_API_KEY` is shared by definition; it maps to Growwex only | Prefer issuing Growwex a per-organisation key and retiring the legacy one |

## D. Operational notes
- Middleware adds one query per request (membership + owner flag in one query); `/engage/` pages add one more for the package check.
- `crm.tests_staff_attendance` takes about 210 s but passes.
- PostgreSQL-only test `crm.tests_reliability...test_postgres_only_statistics_are_empty_elsewhere` asserts non-PostgreSQL behaviour and fails on PostgreSQL by design (not a regression).
- Migration `crm 0033` takes a short `ACCESS EXCLUSIVE` lock per table while adding indexed columns. On the synthetic 50,000-row tables it ran in 3 s; the real largest table decides (A1).
- `TENANCY_MODE` rollback: set the environment variable `TENANCY_MODE=off` (or `shadow`) and restart; no code change is needed.
- Not exercised: real Meta WhatsApp traffic, real n8n workflows, Render's PostgreSQL version, load with many organisations, Safari/Firefox/real phones.
