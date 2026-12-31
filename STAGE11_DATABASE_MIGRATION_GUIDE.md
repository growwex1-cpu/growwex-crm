# Stage 11 — Database migration guide
No new migration in Stage 11. Compared with GitHub `main` (27 Nov 2026, single organisation) there are many.

## Rehearsal result (PostgreSQL 16, synthetic data)
Old `main` schema with 500 leads and 300 contacts → upgraded with this code: PASS. Users, password hashes, leads,
contacts and audit rows identical; every row joined the Growwex organisation; the old superuser became Platform Owner;
lead IDs continued. Restoring the pre-upgrade dump: identical. Fresh install: PASS after the fix below.
Your real data may contain cases synthetic data does not. Rehearse on a **copy** of production first.

## Procedure
1. Stop writes (maintenance window). Back up:
   `pg_dump --format=custom --no-owner -f before.dump "<database url>"` and copy the uploaded files.
2. Restore into a spare database and upgrade that copy first:
   `pg_restore --no-owner -d "<spare url>" before.dump`
3. Count rows before and after (`auth_user`, `crm_lead`, `crm_contact`, `crm_auditlog`).
4. `python manage.py migrate --noinput` (Render's `build.sh` already does this).
5. `python manage.py seed_org_catalog` then `--apply` if organisations are listed (they have no requirement list).
6. `python manage.py preflight`, sign in, open a lead, create a test lead.

Fresh install instead: `migrate` → `create_initial_superuser` → `promote_platform_owner <username>`.

## Rollback
Do not reverse migrations. Redeploy the previous commit **and** restore `before.dump` into a new database, then point
`DATABASE_URL` at it. Anything entered after the backup is lost, so decide quickly.

## What users will notice after upgrading from `main`
Organisation admins and the owner must set up two-step verification; n8n URLs must be set; staff stay signed in only
if sessions are kept.
