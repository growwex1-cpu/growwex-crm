# IMPLEMENTATION_STATUS: Growwex multi-organization SaaS upgrade

_Last updated: Phase 2 final verification pass. Branch `feature/phase2-final-verification`. Do not redo completed work._

## Status by phase
| Phase | Status |
|---|---|
| 1. Merge performance + queue-fix, baseline, preserve CRM | **DONE** (docs/MERGE_REPORT.md) |
| 2. Tenant isolation / multi-organization foundation | **IMPLEMENTED, INDEPENDENTLY RE-AUDITED, NOT RELEASE READY.** Verified on SQLite **and on PostgreSQL 16 (local, synthetic data)**. Open release gates are listed in `PHASE2_RELEASE_CHECKLIST.md` (approval of `crm 0034` / `engage 0004`, rehearsal on a restored copy of the real production database, human sign-off of the UI, decision on the 32 pre-existing failing tests). |
| 3-10 | NOT STARTED. Nothing from Phase 3+ (ERP, payments, trials, marketing) was started in this pass. |

**Nothing has been pushed, deployed or run against a production database.** Every migration run happened on throw-away SQLite files or on a local PostgreSQL 16 database named `gwx_stage` that contained synthetic data. Your `db.sqlite3` is byte-identical to the upload (sha256 checked against the backups).

## Where to read what
| Document | Purpose |
|---|---|
| `PHASE2_FINAL_VERIFICATION_REPORT.md` | Every check that was run, with PASS / FAIL / NOT RUN / BLOCKED / MANUAL REVIEW |
| `PHASE2_POSTGRESQL_REHEARSAL_REPORT.md` | PostgreSQL migration rehearsal: steps, timings, constraints, rollback, restore |
| `PHASE2_SECURITY_REAUDIT.md` | Independent re-audit: what was probed, what was found and fixed |
| `PHASE2_KNOWN_ISSUES.md` | Everything unresolved or deliberately left, with owners' decisions needed |
| `PHASE2_RELEASE_CHECKLIST.md` | The gated release procedure (includes Windows PowerShell commands) |
| `PHASE2_ROLLBACK_GUIDE.md` | How to undo Phase 2 at each level (env switch, code, migrations, restore) |
| `docs/tenancy/TENANT_MIGRATION_PLAN.md` | Design (now reconciled with the migrations that actually exist, section 9) |
| `docs/tenancy/RUNBOOK_BACKUP_MIGRATE_VALIDATE_ROLLBACK.md` | Operational runbook (updated with the real migration names) |
| `docs/tenancy/PLATFORM_LEVEL_ALLOWLIST.md` | The only files allowed to use unscoped data access (CI-guarded) |

## What Phase 2 contains (all present in the repository)
- `tenancy/` app: Organization, OrganizationMembership (one active membership per user), PlatformOwner (separate table), Package, OrganizationSubscription, OrganizationApiKey (hash only), PlatformAuditLog, PlatformSetting.
- 41 tenant models on `TenantModel` with a fail-closed `TenantManager`; `TENANCY_MODE` = `enforce` (default) | `shadow` | `off` (instant rollback switch).
- Organisation context only from server-side membership (platform owner: audited workspace session); suspended / archived organisations locked out.
- Org-aware: jobs, threads, management commands, lead-sync drain, cache keys, import uploads, n8n/leads API keys, Android device tokens, WhatsApp webhook routing.
- Platform console `/platform/`, organisation admin dashboard `/organisation/`, Django `/admin/` only for an active PlatformOwner.
- Migrations (in order): `tenancy 0001`, `crm 0033`, `engage 0003`, `tenancy 0002` (Growwex backfill), `tenancy 0003`, `tenancy 0004` (unique, locked lead prefix), `crm 0034` + `engage 0004` (**per-organisation unique constraints, needs your approval before any production run**).
- NOT in Phase 2 (unchanged): `organization_id` is still NULLABLE (step F "NOT NULL" is deliberately not done), MFA/passkeys, ERP, payments, trials.

## What this verification pass changed (found by the re-audit, all fixed and covered by regression tests)
1. `platform_scope()` used to override an inner `organization_context()`: staff created for a NEW organisation could receive Growwex's Role. Explicit organisation context now always wins. A new guard also refuses saving a row that points at another organisation's row.
2. The creation wizard rendered the `name` and `email` inputs twice (found only in a real browser): the empty copy won and organisation creation from the UI failed. Fixed; a test now asserts every field is rendered exactly once.
3. The support-mode banner never rendered, and CRM pages had none. Fixed (banner on every page while a platform owner is inside a workspace).
4. One-time credentials (temporary admin password, API key) were kept in the session store. They are now rendered straight into the single response and never stored.
5. The Lead ID prefix was editable and in-process cached forever: changing it would have rewritten every displayed Lead ID. It is now unique, locked after creation and cached with a 5-minute TTL (`tenancy 0004`).
6. The WhatsApp single-organisation compatibility fallback was too broad. It now applies only when exactly one WhatsApp configuration exists, the event names no other phone number, the signature verifies, and `ENGAGE_LEGACY_SINGLE_ORG_ROUTING` is not 0.
7. Service-layer assignment now refuses a target user from another organisation (defence in depth; no HTTP exploit was found).
8. Packages list was not paginated and the organisation dashboard admin list was unbounded: both now cap at 10.
9. Mobile tables needed sideways scrolling to reach the actions: tables become cards below 820 px.
10. The test runner is now database-agnostic (it broke on PostgreSQL in migration-upgrade tests).

## Approved decisions (from you, session 2)
1. One shared PostgreSQL database, `organization_id` isolation enforced at every query, API, job, webhook, file access and export.
2. First organization: **Growwex**; existing Kota Money CRM data assigned to it unchanged (Lead ID prefix stays `KM` so Sheets/n8n keep matching).
3. Payments: Razorpay architecture; credentials only in environment variables; **no live payments until you approve the configuration**.
4. ERP release 1: Sales, Purchase, Inventory, Products/Catalog, Warehouse, Finance/Accounting, Reports; extensible for future modules.
5. Telegram: dedicated Super Admin bot; you will provide token and owner chat id; nothing placeholder is ever wired as working.
6. AI agents: monitoring and proposed repairs in an isolated staging environment only; no autonomous production DB changes, permission changes or deployments; every sensitive action needs your approval.
7. Security: Super Admin is a separate platform-owner role (exclusive); organization Admins never reach global operations or other organizations' data.
Rules in force: no destructive migrations, no production DB changes, no push to main, no Render deploy, IMPLEMENTATION_STATUS.md updated after every phase.

## History: session 2 planning artefacts (superseded by Phase 2; kept for the record)
| File | Purpose |
|---|---|
| `docs/tenancy/TENANT_MIGRATION_PLAN.md` | the design and the step A-F migration sequence for your review |
| `docs/tenancy/QUERY_SITE_INVENTORY.md` + `query_sites.csv` | measured query-site inventory (generated by `scripts/tenancy/scan_query_sites.py`, read-only, no Django) |
| `docs/tenancy/RUNBOOK_BACKUP_MIGRATE_VALIDATE_ROLLBACK.md` | backup, rehearsal, validation and rollback procedures |
| `docs/tenancy/sql/01..04_*.sql` | read-only PostgreSQL validation scripts generated from the models (generated here, **not executed on PostgreSQL**) |
| `scripts/static_checks.py` | fixed a false failure (it ignored `engage:` URLs); now PASS |

### Corrections to numbers I gave earlier
* "~1,800 query sites" was a text grep that also counted tests and chained calls. Measured: **584 ORM entry points** in production code (526 on tenant models), + 60 chained mutations, + 108 `.save(` and 31 `.delete(`; 0 raw SQL; 58 id-bearing routes; 9 token/API endpoints.
* "41 models" was an addition slip (35+6). Correct: **44 models; 41 tenant-scoped; 3 platform-global** (AccessControl is unmanaged, so 43 tables).

### Findings that change the plan (details in the plan, section 1)
* `/admin/` is mounted: any superuser sees all rows. It must be restricted to platform owners before a second organization exists.
* `is_superuser` (30 sites) currently means "top admin of the only company": it must never become cross-organization power.
* `bi.py` caches by filters only (no user/org): would leak across organizations; every cache key needs the org.
* 51 User/Group/Permission query sites (staff lists, `staff/<user_id>/...`) need membership-based scoping: the highest IDOR risk.

## Next actions (current)
**You:**
1. Review `PHASE2_KNOWN_ISSUES.md` and decide: (a) approve or reject `crm 0034` / `engage 0004` for production; (b) whether existing CRM data grids (50 per page, user selectable) must also become 10 per page; (c) MFA/passkeys timing for the Platform Owner.
2. Restore a recent production backup into a **separate** PostgreSQL database and run `scripts/tenancy/rehearse_postgres.py`-style checks against it (the checklist has the exact PowerShell commands); send me the validation output.
3. Open the UI yourself (`PHASE2_RELEASE_CHECKLIST.md` section 4) and sign off or list defects.
**Me (after your answers):** fix what the production-copy rehearsal and your UI review find; then, only if you approve, the NOT NULL / final-constraint migration (step F) with its own rehearsal.

## Local verification (Windows PowerShell, from the project root)
```
powershell -ExecutionPolicy Bypass -File scripts\verify_growwex.ps1
```
It creates its own `.venv-verify`, uses only `kota_money.settings_test` (throw-away SQLite; production is never touched), and writes `verification_logs\verify-<time>.log`.
Send me the SUMMARY table at the end of that log (and any FAIL output). (Historical note from session 2; the Phase 2 commands are in `PHASE2_RELEASE_CHECKLIST.md`.) Expected on the merged project at that time: "Python static checks" now PASS (it failed on `engage:` URLs before); `manage.py check`, migration consistency, the full test suite and collectstatic are the checks that have **never been executed** in my environment. The log marks anything it could not run as BLOCKED; it never reports PASS unless the command exited 0.
Also run once (same venv): `python scripts\tenancy\scan_query_sites.py` (read-only) if you want to reproduce the inventory.

## Supplied n8n workflows: findings (starting point for Phase 7)
None is tenant-aware (no organization identifier anywhere).
| Workflow | Finding |
|---|---|
| Lead Sync (25 nodes, live) | newer than the repo copy (now adopted). Hard-coded: one Google Sheet id, one Apps Script URL, one Gmail + one WhatsApp credential, owner e-mail. Needs organization-keyed Sheet/WhatsApp/Gmail resolution |
| WhatsApp Delivery Status (gateway, live) | newer than the repo's redacted copy (new Growwex Gateway webhook node); one shared header-auth credential, no organization routing |
| Sync Health Alert | hard-coded CRM base URL and owner e-mail; single credential |
| Follow-up Reminders | hard-coded CRM base URL; single credential; per-staff e-mails come from the CRM |
| Error Notifier | hard-coded recipient e-mail; no tenant context |
| Auth E-mail | **still contains `CHANGE-ME` for `ALLOWED_LINK_PREFIX` and `SIGNING_SECRET` and is marked active**: as exported it answers 500 "workflow not configured", so password-reset / verification e-mails would fail. If this is what is live, configure it (your CRM public URL + the value of `N8N_WEBHOOK_SECRET`). It also does not yet answer the CRM's `webhook_test` event (Test Connection will show HTTP 400 until the guard in docs/n8n/webhook_test_event_guard.json is added after its signature check) |
Also: the Apps Script URL and Sheet id are committed in the repo copy of Lead Sync. Treat the Apps Script URL as a secret-capability URL: consider rotating it.

## Changed files (session 2 history; Phase 2's changes are in `git diff 7eee232..HEAD`)
Session 1: see docs/MERGE_REPORT.md. Session 2: docs/tenancy/* (new), scripts/tenancy/* (new), scripts/static_checks.py (fix), IMPLEMENTATION_STATUS.md, CHANGELOG.md.
Migration status: crm 0001-0032 (0031-0032 from the webhook work), engage 0001-0002; **no new migration** in sessions 1-2.


---
## Hardening & release closure (latest)
**Technically hardened:** yes for the items below, with passing automated tests. **Release status: NOT RELEASE READY** (production-copy rehearsal and human sign-off pending).

| Area | Status | Where |
|---|---|---|
| Baseline test failures (32) | Done | `docs/reports/PHASE2_DJANGO_TEST_REPORT.md` |
| Platform Owner MFA | Done (needs real-device check) | `tenancy/mfa.py`, `owner_security.py`, `views_security.py`, `docs/security/MFA_SETUP_AND_RECOVERY.md` |
| Login throttling | Done | `tenancy/throttle.py`, `docs/security/LOGIN_SECURITY.md` |
| Owner session security | Done | `tenancy/security.py`, `docs/security/SESSION_SECURITY_POLICY.md` |
| Universal pagination (10) | Done, residuals listed | `docs/reports/UNIVERSAL_PAGINATION_TEST_REPORT.md` |
| Storage abstraction | Done (mock-tested), default local | `tenancy/storage.py`, `docs/operations/PERSISTENT_STORAGE_GUIDE.md` |
| N8N key retirement tooling | Done, key untouched | `docs/migration/N8N_API_KEY_MIGRATION.md` |
| Identity scoping | Assessed only | `docs/security/IDENTITY_SCOPING_ASSESSMENT.md` |
| WhatsApp routing | Documented; usage marker missing | `docs/operations/WHATSAPP_ROUTING.md` |
| Migrations | `tenancy 0005`, `0006` (reversible, PG-verified) | `tenancy/migrations/` |
| Passkeys, real prod rehearsal, NOT NULL org id | Not done | Known Issues |
