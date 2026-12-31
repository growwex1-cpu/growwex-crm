# Runbook: backup, migrate, validate, roll back (tenant migration)

**Procedures only. Nothing here has been run.** Never run any step against production first: always rehearse on a restored copy
(staging). Windows PowerShell is shown where you work locally; the `psql`/`pg_dump` commands run anywhere those tools are installed.
`DATABASE_URL` below means the connection string of the database named in each step; copy it from the Render dashboard
(never paste it into chat or Git).

## 0. Gate (must all be true before step 1)
- [ ] Your local Django results for this merged project are green (see "Local verification" in IMPLEMENTATION_STATUS.md) and have been reviewed.
- [ ] You approved `TENANT_MIGRATION_PLAN.md`.
- [ ] A **staging** PostgreSQL database exists (separate from production).
- [ ] You know the largest table's row count (step 2).

## 1. Backup (production, read-only operation)
1. Render dashboard -> your PostgreSQL -> **Backups**: create a manual backup and note its timestamp. (Render paid plans keep point-in-time recovery; free databases do not, so also do step 2.)
2. Logical dump you control:
   ```
   pg_dump --format=custom --no-owner --no-privileges --file growwex_prod_YYYYMMDD_HHMM.dump "$DATABASE_URL"
   ```
   Store it outside the repo (never commit dumps: `.gitignore` already blocks `*.dump`, `*.sql`, `*.bak`).
3. Record a checksum of the file: `Get-FileHash growwex_prod_*.dump -Algorithm SHA256` (PowerShell) or `sha256sum`.
4. **Prove the backup restores** (a backup nobody restored is not a backup):
   ```
   createdb growwex_restore_test
   pg_restore --no-owner --no-privileges --dbname growwex_restore_test growwex_prod_YYYYMMDD_HHMM.dump
   ```
   then run section 2 against `growwex_restore_test` and compare with production.

## 2. Baseline evidence (read-only SQL, safe on production)
```
psql "$DATABASE_URL" -X -A -f docs/tenancy/sql/01_pre_counts.sql      > before_counts.txt
psql "$DATABASE_URL" -X -A -f docs/tenancy/sql/02_pre_checksums.sql   > before_checksums.txt
psql "$DATABASE_URL" -X -A -f docs/tenancy/sql/03_relationship_integrity.sql > before_integrity.txt   # expect empty
```
These scripts are generated from the models by `scripts/tenancy/gen_validation_sql.py`; they contain only `SELECT`s. They were generated here but
**Executed on PostgreSQL 16** (local, synthetic data, `scripts/tenancy/rehearse_postgres.py`): 01, 02, 03 and 04 all run cleanly and 04 returns 0 violations after the backfill. Still to be run by you against a restored copy of your real backup.
If `before_integrity.txt` is not empty, stop: the production data already has orphaned relationships and the plan must account for them first.
From `before_counts.txt` read the largest table: it decides plain vs `NOT VALID` for migration B (plan section 3).

## 3. Rehearsal on staging
1. Restore the dump into the staging database (step 1.4 commands).
2. Point a local copy of the project at it **only through an environment variable in your shell** (`$env:DATABASE_URL = "..."` in PowerShell); never edit settings files with credentials.
3. Apply the migrations ONE AT A TIME, in this order (they exist; the first six are the ones for a first release, the last two need the owner's approval):
   `migrate tenancy 0001` -> `migrate crm 0033` -> `migrate engage 0003` -> `migrate tenancy 0002` (backfill) -> `migrate tenancy 0003` -> `migrate tenancy 0004` -> [approval] `migrate crm 0034` -> `migrate engage 0004`.
   `scripts/tenancy/rehearse_postgres.py` does exactly this on a local database with checks after every step (see PHASE2_POSTGRESQL_REHEARSAL_REPORT.md).
4. After each step run section 4. Then run the full Django suite against the staged schema.
5. Practise the rollback (section 5) on staging at least once per step.

## 4. Validation after each step (on staging first, then production)
```
psql "$DATABASE_URL" -X -A -f docs/tenancy/sql/01_pre_counts.sql    > after_counts.txt
psql "$DATABASE_URL" -X -A -f docs/tenancy/sql/02_pre_checksums.sql > after_checksums.txt
fc before_counts.txt after_counts.txt           # PowerShell (Linux/macOS: diff)
fc before_checksums.txt after_checksums.txt     # must be IDENTICAL: the fingerprint ignores organization_id
psql "$DATABASE_URL" -X -A -f docs/tenancy/sql/03_relationship_integrity.sql        # must print nothing
psql "$DATABASE_URL" -X -A -f docs/tenancy/sql/04_post_backfill_checks.sql          # after step C: must print nothing
```
Pass criteria: only the intended new tables differ in the counts; every checksum identical; scripts 03 and 04 print no rows.
Anything else = stop, do not continue, keep the evidence files.
Application checks after step C: sign in as an existing Admin and a Staff user; open Leads, My Leads (reference-based view), Contacts, Calling, Follow-ups,
Attendance (including lunch), Documents, Reports/Exports, Settings -> Integrations; create a test lead and watch it sync to the Sheet (row colour correct);
send/receive a WhatsApp test message; run the n8n Test Connection buttons.

## 5. Rollback
| If the problem appears after | Do this | Data impact |
|---|---|---|
| A (organization tables) | `python manage.py migrate crm 0032` | drops the two new tables only |
| B (nullable columns) | `python manage.py migrate crm 0033` | drops the new `organization_id` columns only |
| C (backfill) | `python manage.py migrate crm 0034` (the reverse sets `organization_id` back to NULL and removes Growwex + memberships) | no existing column or row is modified; fingerprints return to `before_checksums.txt` |
| D / E (code releases) | redeploy the previous release; set `TENANCY_MODE=shadow` or `off` first if the site is up | none |
| F (approved constraint step) | reverse migration restores the old unique indexes **only if no second organization has colliding values**; otherwise restore from the section 1 backup | restoring a backup loses everything written after it: prefer fixing forward |
Last resort (data corruption suspected): stop writes (Render: suspend the web service and worker), restore the verified dump into a **new** database, verify with section 4, then switch the service's `DATABASE_URL` to it. Do not overwrite the damaged database until you have compared it.
Do not run any `DROP`, `TRUNCATE` or `DELETE` by hand during rollback.

## 6. What I will never do without your explicit approval
Run anything against production, change `build.sh`, push to `main`, deploy to Render, apply step F, or drop/replace an existing constraint.
