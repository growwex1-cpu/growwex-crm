# Phase 2: rollback guide

Rollback has four levels. Use the lowest level that solves the problem. Levels 1-2 need no database change. **Never run any `DELETE`, `TRUNCATE` or `DROP` by hand.** All rehearsals below were executed on PostgreSQL 16 / SQLite with synthetic data (PHASE2_POSTGRESQL_REHEARSAL_REPORT.md); the same steps on production are NOT yet rehearsed on your real backup.

## Level 1: stop enforcing isolation (seconds, no deploy)
Set the environment variable `TENANCY_MODE=off` (everything works as before the managers were scoped; context, suspension and Engage gating still apply) or `shadow` (also logs every unscoped query to the `tenancy` logger). Restart the service. Use this if a code path unexpectedly raises `TenantContextMissing`. Re-enable with `enforce` after the cause is fixed.
Related switch: `ENGAGE_LEGACY_SINGLE_ORG_ROUTING=0` disables the WhatsApp single-organisation fallback.

## Level 2: redeploy the previous code release (code-only rollback, schema stays migrated)
Redeploy the previous release (the commit before Phase 2: `7eee232`). **Verified:** the original code was run (from a separate worktree of `7eee232`) against the fully migrated PostgreSQL schema and could read 50,000 leads, create / edit / delete a lead, a contact and an activity, and produce `KM-<pk>` ids (PASS). The additive migrations (new nullable columns, new tables) do not disturb it.
Caveats: (1) rows written by the old code have `organization_id = NULL`: before going forward again run `python manage.py backfill_null_organizations --org growwex` (dry run) and then `--apply`; (2) the old code ignores memberships, packages and suspension, so do not rely on them while it runs; (3) `crm 0034`/`engage 0004` stay in place and only matter if a second organisation already exists.

## Level 3: reverse the migrations (one at a time, newest first)
Take a fresh backup first (`pg_dump -Fc`). Then, on the SAME database:
```
python manage.py migrate engage 0003    # reverses engage 0004 (restores global unique indexes; FAILS LOUDLY if two organisations share a value)
python manage.py migrate crm 0033       # reverses crm 0034
python manage.py migrate tenancy 0003   # reverses tenancy 0004 (lead prefix unique)
python manage.py migrate tenancy 0002   # reverses tenancy 0003
python manage.py migrate tenancy 0001   # reverses the Growwex backfill (sets organization_id back to NULL; removes memberships, the Growwex subscription, platform owner row, default packages are left to the next step)
python manage.py migrate engage 0002
python manage.py migrate crm 0032       # drops the organization columns
python manage.py migrate tenancy zero   # drops the tenancy tables
```
Measured on 305,869 rows: the full reverse took about 16 s in total (largest: `tenancy 0002` 5.9 s, `crm 0033` 6.2 s). After the full reverse the rehearsal compared every table to the pre-migration snapshot: identical (counts and md5), original unique indexes back.
If a reverse step fails because two organisations hold the same value (Role key, Setting key, etc.), that is the safety net working: either rename the duplicate in the newer organisation or use Level 4.
Data created in a second organisation during Phase 2 is lost from the application's view after the reverse (it is not deleted until you drop the tenancy tables); take the backup first and keep it.

## Level 4: restore the backup
1. Stop the application. 2. Restore the pre-migration `pg_dump` into a NEW database (`pg_restore --no-owner -d <new>`), never over the only copy. 3. Compare counts and checksums with `docs/tenancy/sql/01_pre_counts.sql` / `02_pre_checksums.sql`. 4. Point the service at the restored database via an environment variable. 5. Deploy the previous code release.
Demonstrated on synthetic data: dropping the schema and restoring the pre-tenancy dump reproduced every table exactly, and migrating the restored database forward again produced identical content.

## Decision table
| Symptom | Level |
|---|---|
| Pages return 403/500 mentioning "organisation context" | 1 (then fix) |
| Lockout of the Platform Owner | `python manage.py promote_platform_owner <username> --force` (server shell), no rollback needed |
| A wrong organisation status / package | Platform console (suspend/activate, assign package); no rollback |
| n8n or WhatsApp stops delivering after release | 1, then check the key / phone number mapping (`PHASE2_SECURITY_REAUDIT.md` sections 4-5) |
| Data corruption suspected | Level 4 |
