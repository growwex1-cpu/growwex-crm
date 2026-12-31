# Phase 2: release checklist (controlled release)

Status today: **NOT RELEASE READY** (see PHASE2_FINAL_VERIFICATION_REPORT.md section 9). Do each gate in order; stop at the first failure. Nothing in this checklist pushes or deploys anything by itself.

## 0. Gates and owners
| Gate | Status | Owner |
|---|---|---|
| G1 You reviewed PHASE2_KNOWN_ISSUES.md and answered decisions A2, A3, C1, B1/B2 | OPEN | you |
| G2 Rehearsal on a restored copy of the REAL production backup (section 3) | OPEN | you run, I analyse |
| G3 Human UI sign-off (section 4) | OPEN | you |
| G4 Approval of `crm 0034` / `engage 0004` for production | OPEN | you |
| G5 Release plan: shadow first, then enforce (section 5) | OPEN | you |
| G6 Backup taken and restore proven immediately before the release (section 6) | OPEN | you |

## 1. Prerequisites (Windows PowerShell, from the project root)
```powershell
git fetch --all
git checkout feature/phase2-final-verification
git log --oneline -3                       # shows the verification commit on top of a5fa438
py -3.12 -m venv .venv-p2
.\.venv-p2\Scripts\Activate.ps1
pip install -r requirements.txt
```
PostgreSQL client tools (`psql`, `pg_dump`, `pg_restore`) must be on PATH (PostgreSQL 16 installer, "Command Line Tools").

## 2. Reproduce the automated verification (SQLite, throw-away files)
```powershell
$env:DJANGO_SETTINGS_MODULE = "kota_money.settings_test"
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py migrate --plan
python manage.py test tenancy --noinput                                   # 117 tests
python scripts\tenancy\guard_forbidden_patterns.py
python scripts\tenancy\rehearse_migration.py                               # 8 checks, SQLite
python scripts\tenancy\smoke_existing_growwex.py                           # legacy-shaped DB over HTTP
# the existing suites (each module runs; compare failures with the 32 listed in PHASE2_KNOWN_ISSUES.md A3)
python manage.py test crm engage --noinput
```
`crm.tests_staff_attendance` alone takes about 4 minutes; the whole run takes roughly 30-40 minutes on a laptop.

## 3. Rehearsal on YOUR production backup (separate database only)
**Never point these at the live database.** Use a NEW local or staging PostgreSQL database.
```powershell
# 3.1 restore a recent backup into a NEW database
createdb -h localhost -U postgres gwx_stage_real
pg_restore -h localhost -U postgres --no-owner -d gwx_stage_real path\to\production_backup.dump
# 3.2 point ONLY this shell at it (never edit settings files with credentials; never print the URL)
$env:DATABASE_URL = "postgres://USER:PASSWORD@localhost:5432/gwx_stage_real"
$env:DJANGO_SETTINGS_MODULE = "kota_money.settings"
# 3.3 BEFORE: read-only validation (save the outputs)
psql $env:DATABASE_URL -X -A -f docs\tenancy\sql\01_pre_counts.sql      > before_counts.txt
psql $env:DATABASE_URL -X -A -f docs\tenancy\sql\02_pre_checksums.sql   > before_checksums.txt
psql $env:DATABASE_URL -X -A -f docs\tenancy\sql\03_relationship_integrity.sql > before_integrity.txt   # must be empty
# 3.4 take a dump of the staging copy (rollback proof)
pg_dump -Fc -f stage_before_tenancy.dump $env:DATABASE_URL
# 3.5 apply the migrations ONE AT A TIME; after each, repeat 01/02 and compare with the BEFORE files
python manage.py migrate tenancy 0001
python manage.py migrate crm 0033
python manage.py migrate engage 0003
python manage.py migrate tenancy 0002        # Growwex backfill
psql $env:DATABASE_URL -X -A -f docs\tenancy\sql\04_post_backfill_checks.sql   # every query must return 0 rows
python manage.py migrate tenancy 0003
python manage.py migrate tenancy 0004
# 3.6 ONLY after your approval (gate G4), on the staging copy:
python manage.py migrate crm 0034
python manage.py migrate engage 0004
# 3.7 prove the rollback on staging, then forward again (PHASE2_ROLLBACK_GUIDE.md level 3)
# 3.8 prove the restore: restore stage_before_tenancy.dump into ANOTHER new database and compare counts/checksums
```
Send me: the before/after count files, the output of `04_post_backfill_checks.sql`, timings of each migrate command, and any error text (never the credentials).

Also run on the staged copy: `python scripts\tenancy\smoke_existing_growwex.py` is for synthetic data only; instead start the app locally against the staged database and click through: sign in as an existing admin, open leads/contacts/staff, search by a known `KM-` id, open a lead, export a report.

## 4. UI sign-off (human, real devices)
Run locally, e.g. `python manage.py runserver` with the staged database and sign in as the Platform Owner. Check on a desktop browser, a tablet and a phone (or browser dev-tools device mode), in Chrome and at least one of Safari/Firefox:
- [ ] `/platform/` overview, Organisations (search, filters, sort, 10 per page, pager keeps filters), create wizard (all 4 steps, validation messages, credentials shown once), edit, suspend / activate / archive dialogs, Users, Subscriptions, Packages & Plans, Payments (billing state only), Platform Activity, Global Settings, workspace switch (banner everywhere, exit button).
- [ ] `/organisation/` as an organisation admin: plan, user limit, API key issue / revoke, staff creation refused at the user limit.
- [ ] An organisation admin gets 404 on `/platform/` and cannot sign in to `/admin/`.
- [ ] Mobile: no sideways scrolling, tables show as cards, menu button works.
Record defects as a list; I will fix them.

## 5. Release plan (only after G1-G4)
1. Deploy the new code with the environment variable `TENANCY_MODE=shadow`. The additive migrations run first (the six listed above). Watch the `tenancy` log for "queried without organisation context" warnings for a few days of normal use.
2. If clean, switch to `TENANCY_MODE=enforce` (this is also the code default). Keep `TENANCY_MODE=off` in mind as the instant rollback (PHASE2_ROLLBACK_GUIDE.md level 1).
3. Run `crm 0034` / `engage 0004` only when you approve it and before a second organisation is created.
4. Set `ENGAGE_LEGACY_SINGLE_ORG_ROUTING=0` once Growwex's WhatsApp phone number id is saved in its configuration.
5. Create the first additional organisation with the wizard; sign in as its admin; verify isolation by hand against Growwex.

## 6. Day-of-release safety
- [ ] Fresh `pg_dump -Fc` of production, restored into a NEW database and checked with `01_pre_counts.sql` (counts equal).
- [ ] Previous release id noted for redeploy; rollback guide printed or open.
- [ ] Platform Owner account verified (`python manage.py show_super_admins`; `python manage.py check` shows no `tenancy.W001`).
- [ ] The legacy `N8N_API_KEY` environment variable is unchanged (Growwex's n8n keeps working).

## 7. After the release
- [ ] Growwex staff can sign in, see all their leads and contacts, and new leads get `KM-<pk>`.
- [ ] n8n Lead Sync delivers; WhatsApp events arrive in Engage.
- [ ] Platform Activity shows only expected entries.
- [ ] Decide on the open items of PHASE2_KNOWN_ISSUES.md section B.


---
## Hardening closure checklist (latest). Overall: **NOT RELEASE READY**
Automated (done, evidence in `docs/reports/PHASE2_DJANGO_TEST_REPORT.md`):
- [x] 32 baseline failures resolved without skipping/weakening tests
- [x] Full suite 2,103 tests, 0 failures (SQLite); synthetic PostgreSQL pass (chunk 4 caveat in report)
- [x] `makemigrations --check` clean; new migrations reversible, verified on synthetic PostgreSQL
- [x] Owner MFA, login throttling, session policy, pagination, storage, API-key isolation tests

Still required before release (owner / human):
- [ ] Real production-copy PostgreSQL rehearsal and separate approval (`crm 0034`, `engage 0004`, `organization_id NOT NULL`)
- [ ] Human UI sign-off: all listings and pagers, Follow-ups page, lazy-panel pagers
- [ ] MFA enrolment, challenge, recovery code and admin reset exercised with a real authenticator app on staging
- [ ] Render config: `AUTH_THROTTLE_TRUSTED_PROXIES=1`; `MFA_ENCRYPTION_KEYS` decided; `PLATFORM_OWNER_MFA_REQUIRED` left on
- [ ] Decide storage: bucket + approval before any `storage_migrate --execute --owner-approved`
- [ ] Decide legacy `N8N_API_KEY` retirement date (do not revoke until every workflow uses an organisation key)
- [ ] Decide on organisation-scoped identities and passkeys (not built)
- [ ] Take a database backup before any production migration (existing rollback guide applies; `tenancy 0005/0006` reverse cleanly)
