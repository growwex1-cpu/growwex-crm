# Phase 2: PostgreSQL migration rehearsal report

Status key: **PASS** executed and passed · **FAIL** executed and failed · **NOT RUN** · **BLOCKED** · **MANUAL REVIEW**

## Environment (what was and was not rehearsed)
| Item | Value |
|---|---|
| Database | PostgreSQL 16.16 installed in the sandbox, database `gwx_stage`, role created for this purpose, **localhost only** |
| Data | **Synthetic** (305,869 rows in 46 tables: 60+1 users, 50,000 leads, 50,000 contacts, 100,000 activities, 50,000 assignment-history rows, 50,000 audit-log rows, 5,000 segment links, attendance, settings, holiday) |
| Production database | **NOT TOUCHED. NOT CONNECTED.** The script refuses any host except localhost and any database whose name does not contain `stage`, `rehearsal` or `gwx_`, and it never reads `DATABASE_URL` |
| Real production copy | **NOT RUN.** No production backup was available to me. This is the main remaining gate (see PHASE2_RELEASE_CHECKLIST.md) |
| Script | `scripts/tenancy/rehearse_postgres.py` (reproducible: `--rows N`, `--report out.json`) |
| Result | **PASS: 41 of 41 checks** (final run, after `tenancy 0004` was added) |

## Steps executed, one migration at a time (timings on this sandbox, 305,869 rows)
| Step | Result | Time |
|---|---|---|
| Build pre-tenancy schema (`crm 0032`, `engage 0002`) and seed | PASS | 2.6 s + 13.9 s |
| `pg_dump -Fc` of the pre-tenancy database | PASS | 0.6 s |
| `tenancy 0001_initial` | PASS | 0.2 s |
| `crm 0033_tenancy_nullable_org` (adds 35 nullable FK columns + indexes) | PASS | 3.2 s |
| `engage 0003_tenancy_nullable_org` (6 tables) | PASS | 0.5 s |
| `tenancy 0002_backfill_growwex` (backfill of all rows, memberships, owner, packages) | PASS | 8.2 s |
| `tenancy 0003_platform_settings` | PASS | 0.1 s |
| `tenancy 0004_unique_lead_prefix` | PASS | 0.2 s |
| `crm 0034_tenancy_per_org_uniques` | PASS | 0.8 s |
| `engage 0004_tenancy_per_org_uniques` | PASS | 0.3 s |

After EVERY step the script re-checked: row count and md5 of every table's content (all columns except `organization_id`) equal to the pre-migration snapshot (**PASS**, 46 tables), and no orphaned foreign key (**PASS**, 92 single-column FKs checked explicitly, not only trusting the constraints).

## Backfill checks (after `tenancy 0002`)
| Check | Result |
|---|---|
| 0 rows with NULL `organization_id` in all 41 tenant tables | PASS |
| Every row of every tenant table belongs to Growwex; per-table counts equal the pre-migration counts | PASS |
| Growwex lead prefix is `KM` | PASS |
| Every existing user has an active membership | PASS |
| The single existing superuser became the Platform Owner (no lockout) | PASS |
| Lead primary keys unchanged (md5 of the ordered id list), so `KM-<pk>` ids are preserved | PASS |
| Repository validation SQL `01_pre_counts`, `02_pre_checksums`, `03_relationship_integrity` run on PostgreSQL | PASS |
| `04_post_backfill_checks.sql`: 41 queries, all return 0 rows (0 violations) | PASS |

## Unique constraints (`crm 0034` / `engage 0004`)
| Check | Result |
|---|---|
| Global unique indexes replaced by per-organisation unique indexes (compared by index definition) | PASS (12 global unique indexes dropped, 12 per-organisation ones added) |
| Two organisations may hold the same Setting key; the same organisation may not | PASS |
| Reverse of `crm 0034` FAILS LOUDLY while two organisations share a value, and leaves the per-organisation indexes in place (no half-applied state) | PASS |
| Reversing `0034`/`0004` with no clashing values restores the ORIGINAL global unique indexes | PASS |
| Existing global duplicate analysis: the pre-migration database had no duplicate values in any re-scoped column (a global unique index cannot have any); on a real database this stays true by construction | PASS (by construction) |

## Rollback and restore
| Check | Result |
|---|---|
| Rollback one migration at a time down to the pre-tenancy state (`engage 0004` -> ... -> `tenancy 0001` -> unapplied) | PASS |
| After the FULL rollback every table's row count and md5 equals the pre-migration snapshot; unique indexes equal the original set | PASS |
| Tenancy tables dropped by the full reverse | PASS |
| Forward again after rollback: identical content (idempotent) | PASS |
| **Backup restore demonstrated**: schema dropped, `pg_restore` of the pre-tenancy dump, every table equals the snapshot; then migrating the RESTORED database forward gives identical content | PASS |
| Reverse timings (largest): `tenancy 0002` 5.9 s, `crm 0033` 6.2 s | recorded |

## Large-table behaviour
Measured on 50,000 rows per large table, 306 k rows total: every forward step ran in under 9 s. `crm 0033` adds indexed FK columns (a metadata-only add, then index builds); on PostgreSQL this takes a brief `ACCESS EXCLUSIVE` lock per table. **MANUAL REVIEW / NOT RUN at production size:** if the real largest table is several million rows, schedule a maintenance window or build indexes concurrently; the table counts from `01_pre_counts.sql` on your real backup decide this.

## Not covered by this rehearsal
- **Real production data shape** (NOT RUN): odd values, orphaned rows, very large tables, other PostgreSQL versions (Render's version was not available to me).
- Online migration under traffic (NOT RUN).
- `organization_id` NOT NULL step F (does not exist).
- Calling records, documents, integrations tables: seeded only as empty tables; their checksums are included (all 46 tables are compared) but they hold no rows in the synthetic data. Real-data comparison of these is part of the production-copy rehearsal.

## Django test suite on PostgreSQL (same database server, test database `test_gwx_pg`)
See PHASE2_FINAL_VERIFICATION_REPORT.md section 3: every module executed; no failure beyond the pre-existing ones, plus one PostgreSQL-only test that asserts SQLite behaviour.
