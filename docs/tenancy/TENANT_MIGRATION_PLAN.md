# Tenant migration plan (Phase 2 design, **now implemented: see section 9 for what actually exists**)

Status: the design below was IMPLEMENTED locally and verified (SQLite + local PostgreSQL 16, synthetic data). It is NOT released. Sections 1-8 are the original design text and keep their original numbering (including migration numbers 0033-0035, which became the names listed in section 9). The text in sections 1-8 that says "will be written" is historical. Evidence behind every number:
`docs/tenancy/QUERY_SITE_INVENTORY.md`, `docs/tenancy/query_sites.csv`, `docs/tenancy/sql/`.

## 0. Approved decisions this plan implements
1. One shared PostgreSQL database; every tenant row carries `organization_id`; isolation enforced at every query, API, job, webhook, file access and export.
2. First organization is **Growwex**. All existing Kota Money CRM data is assigned to it without changing any existing record or relationship.
3. Razorpay later (Phase 4); credentials in environment variables only; live payments stay off until you approve. Not part of Phase 2.
4. ERP release 1 (Sales, Purchase, Inventory, Products/Catalog, Warehouse, Finance/Accounting, Reports) built later on the same `TenantModel` base.
5. Dedicated Super Admin Telegram bot; token and owner chat id supplied by you separately; nothing placeholder is wired as working. Not part of Phase 2.
6. AI agents run only in an isolated staging environment; no autonomous production DB changes, permission changes or deployments. Not part of Phase 2.
7. Super Admin is a separate platform-owner role with exclusive access; organization Admins never reach platform operations or another organization's data.

## 1. What the code looks like today (measured, not estimated)
| Fact | Number / finding |
|---|---|
| Models | 44 (38 `crm`, 6 `engage`). `AccessControl` is unmanaged (no table). **41 tenant-scoped**, 2 global tables (`AuthRequestLog`, `AutomationLog`) |
| ORM entry points (non-test) | **584** (526 on tenant models, 51 on User/Group/Permission, 7 global) + **60** chained `update()/delete()` mutations + 108 instance `.save(` + 31 `.delete(` |
| Raw SQL in production code | **0** (no `.raw`, `.extra`, `cursor.execute`): scoping the manager covers everything |
| Id-bearing routes (IDOR surface) | **58** (sequential integer ids: trivially enumerable across tenants today) |
| Token/API endpoints | 9 (`api/leads/create`, `api/automation/*`, `api/calling/*`, `api/staff-activity/*`) + WhatsApp webhook |
| Management commands | 16 `crm` + 1 `engage`, all single-company |
| `is_superuser` usages | 30 (central: `crm/rbac.py`, `access.py`, `decorators.py`); today it means "top admin of the only company" |
| Django admin | `/admin/` is mounted with 10 registrations: a superuser sees **all** rows (must be restricted to platform owners) |
| File storage | import uploads written to local disk (`importer.upload_dir()`); deferred exports stored in `BackgroundJob`; no `FileField`/media serving |
| Caches | `cache_utils` namespaces keyed by user pk (`contact_batches`, `lead_sources`, `contact_sources`) and **`bi.py` keyed by filters+caps only (no user/org)**; shared-store keys `cb:*`, `kill`, `flag:*`, `levels`, worker heartbeats are global |
| Config | `Setting` = global key/value (27 keys); `WebhookConfig`, `WhatsAppConfig` single-company |
| Lead ID | `display_id` is **derived** from the global primary key (`KM-<pk>`); matched by Google Sheets/n8n on `Lead ID` |
| Globally unique fields to re-scope | `Role.key/name`, `Setting.key`, `Segment.name`, `RequirementCategory.key`, `Lead.external_submission_id`, `CallRecord.external_call_id`, `WebhookConfig.key`, `WhatsAppConfig.workspace_key`, `WhatsAppRawEvent.body_sha256`, `WhatsAppWebhookEvent.dedupe_key`, `uniq_holiday_period` |

## 2. Target design
### 2.1 Tables
* `Organization(id, name, slug, lead_prefix, status[active|suspended|inactive], created_at, ...)`. Row 1 = **Growwex**, `lead_prefix = "KM"` (see 2.5).
* `OrganizationMembership(user, organization, org_role, is_active)`; v1 rule enforced by a partial unique index: a non-platform user has exactly one active membership.
* `PlatformOwner(user, ...)`: separate table, **not** `auth.is_superuser`. Created in Phase 3; Phase 2 only guarantees nothing depends on `is_superuser` for cross-organization power.
* `TenantModel` (abstract): `organization = ForeignKey(Organization, on_delete=PROTECT, db_index=True)`, scoped default manager `objects`, explicit unscoped manager `all_orgs`.

### 2.2 All 41 tenant-scoped models (each gets its own direct `organization_id`; children are denormalised so every query is filterable without a join)
| # | Model | Parent(s) | Unique / constraint change |
|---|---|---|---|
| 1 | StaffProfile | User, Role | one per user (unchanged); org must equal the user's membership org |
| 2 | Role | Group, User | `key` and `name` unique -> unique per organization; Django `Group` names become `org<ID>:<key>` (Group stays global plumbing) |
| 3 | Lead | Requirement*, User | `external_submission_id` -> unique per organization; `create_token` random, stays global |
| 4 | LeadSyncEvent | Lead | per-lead partial uniques unchanged (lead is already org-bound) |
| 5 | Setting | User | `key` unique -> unique per organization (27 keys move to per-org values) |
| 6 | ImportBatch | User, Segment | `code` random, stays global |
| 7 | ImportRowError | ImportBatch | none |
| 8 | ImportReviewRow | ImportBatch, Contact | none |
| 9 | Contact | ImportBatch, User | no database-level unique; duplicate detection (importer / lead guard) must compare within the organization only |
| 10 | AssignmentHistory | Lead, Contact, User | none; **original reference ownership fields untouched** |
| 11 | Activity | Lead, Contact, User | none |
| 12 | TrustedDevice | User | `token_hash` global-unique hash, stays |
| 13 | AttendanceEvent | User, Attendance, TrustedDevice | none |
| 14 | AuditLog | User | org-scoped log; a separate platform audit log arrives in Phase 3 |
| 15 | BackgroundJob | User | carries org; jobs re-validate it on run |
| 16 | DocumentType | none | no database-level unique today; the org column makes the document checklist per organization |
| 17 | LeadDocument | Lead, DocumentType | `uniq_lead_document_type` unchanged |
| 18 | DocumentHistory | Lead, DocumentType | none |
| 19 | Segment | User, Contact | `name` unique -> per organization |
| 20 | ContactSegment | Contact, Segment | `uniq_contact_segment` unchanged |
| 21 | CallDevice | User | `token_hash` stays global |
| 22 | PrivilegedNumber | User | no database-level unique today; any code-level duplicate check becomes per organization |
| 23 | CallRecord | CallDevice, Lead, Contact | `external_call_id` -> unique per organization |
| 24 | Attendance | User, TrustedDevice | `(user, work_date)` unchanged |
| 25 | AttendanceCorrection | Attendance, User | none |
| 26 | Holiday | User | `uniq_holiday_period` -> include organization |
| 27 | StaffPresence | User | none |
| 28 | StaffInactivityPeriod | User | partial uniques unchanged |
| 29 | LunchBreak | User | unchanged |
| 30 | StaffLiveCallActivity | CallDevice, Lead, Contact | unchanged |
| 31 | RequirementCategory | none | `key` unique -> per organization |
| 32 | Requirement | RequirementCategory | unchanged (per category) |
| 33 | RequirementField | RequirementCategory, Requirement | unchanged (per scope) |
| 34 | AuthToken | User | `token_hash` stays global |
| 35 | WebhookConfig | User | `key` unique -> per organization; platform workflows are Super Admin-owned (Phase 7) |
| 36 | WhatsAppConfig | User | `workspace_key` -> per org; **new** global unique `phone_number_id` (routes inbound webhooks to the right org) |
| 37 | WhatsAppWebhookEvent | none | `dedupe_key` -> per organization |
| 38 | WhatsAppMessage | Contact, User | `wamid` is Meta-global, stays unique |
| 39 | WhatsAppApiError | none | none |
| 40 | WhatsAppRawEvent | none | `body_sha256` -> per organization |
| 41 | WhatsAppForwardDelivery | WhatsAppRawEvent | `engage_wfd_event_target_uniq` unchanged |
Global (unscoped): AccessControl (unmanaged), AuthRequestLog, AutomationLog (an `organization` column is added for reporting only). Identity tables (`auth_user`, `auth_group`, `auth_permission`) stay global; **51 User/Group/Permission query sites** are scoped through memberships (helper `org_users()`), not the model manager: they are the highest IDOR risk (`staff/<user_id>/...`).

### 2.3 Enforcement (defence in depth)
1. **Context, never client input.** `organization_context(org)`: a contextvar set by middleware from the signed-in user's membership; set by jobs from the job/event row; set by webhooks from the verified key/phone number id; never from a URL parameter, header, cookie or body.
2. **Fail-closed manager.** `TenantModel.objects` filters by the current org; with no context it **raises** `TenantContextMissing` (it never returns "everything"). `all_orgs` is the only unscoped path; a CI guard script fails the build if `all_orgs`, `_base_manager` or `_default_manager` appear outside an allow-list (platform modules, migrations, tests).
3. **Write guard.** `save()` fills the org from context or raises on mismatch; `bulk_create` and `QuerySet.update(organization=...)` are overridden/blocked; changing an object's organization is forbidden outside a dedicated, audited platform operation.
4. **Cross-tenant relationship guard.** Child org must equal parent org: validated in `save()`/forms and proven in bulk by `docs/tenancy/sql/04_post_backfill_checks.sql` (37 parent/child pairs).
5. **Existence is never leaked:** another organization's object returns 404, not 403.
6. **Optional second layer (Phase 2.5, behind a flag):** PostgreSQL row-level security with `SET LOCAL app.organization_id` per transaction. Risk to evaluate first: connection poolers and Render's connection model; app-level scoping is the primary control.
7. **Rollout switch `TENANCY_MODE = off | shadow | enforce`.** `shadow` logs every query that ran without a context or touched another organization's row, but does not block; `enforce` raises. Staging runs shadow first, then enforce; production follows the same path.

### 2.4 Surfaces beyond ORM queries
| Surface | Today | Required change |
|---|---|---|
| 58 id routes | `get_object_or_404(Model, pk=...)` on global ids | automatically org-scoped through the manager; one cross-tenant test per route (org B user -> org A id -> 404) |
| `api/leads/create/` | one shared secret | per-organization hashed API keys (`OrganizationApiKey`), key -> org; unknown key rejected |
| `api/calling/*`, `api/staff-activity/*` | device token | device -> org (already a FK once scoped); payload `organization_id` ignored/verified equal |
| `api/automation/*` (n8n pull/ack) | one shared header key | per-organization key **or** platform key + HMAC-signed `organization_id`; every response only contains that org's rows |
| `webhook/whatsapp/` | one `WhatsAppConfig` | resolve org from `phone_number_id` -> `WhatsAppConfig`; unknown number: 200 + discard + platform alert; signature verified with that org's app secret |
| Outbound n8n (`lead_sync`, auth e-mail, reminders) | no org in payload | add `organization_id` and org-specific idempotency prefix; n8n resolves config through the CRM (Phase 7) |
| Background jobs and commands | operate on all rows | each command either loops explicitly over organizations (`for org in ...: with organization_context(org)`) or is platform-level and says so: `process_lead_sync`, `run_jobs`, `reap_stalled_jobs`, `auto_end_attendance`, `monitor_staff_activity`, `purge_soft_deleted_contacts`, `retry_auth_emails`, `verify_staff_emails`, `deliver_whatsapp_forwards`, `followup_backfill_report`, `set_office_location` (per org); `ops_diagnose`, `ops_inventory`, `ops_kill_switch`, `perf_audit`, `create_initial_superuser`, `promote_super_admin` (platform) |
| Import uploads | `upload_dir()/<code>.ext` on local disk | `uploads/org_<id>/<code>.ext`; batch lookup is scoped; files never served directly |
| Exports | built from request-scoped querysets | stay scoped; export audit row records org; deferred exports re-validate job org at download |
| Caches | keys by user pk; `bi.py` by filters only | every key includes `org:<id>`; `cache_utils.bump(namespace, org)` |
| Shared store (`cb:*`, `flag:*`, `kill`, heartbeats) | global | platform keys stay global; per-organization breakers become `cb:org<id>:<name>` |
| Django admin | all rows for any superuser | custom `AdminSite` limited to platform owners; org users never reach it |
| `is_superuser` (30 sites) | top admin of the single company | in-org meaning kept (no behaviour change inside Growwex); explicitly **not** cross-org; platform power comes only from `PlatformOwner` |
| Lead IDs | `KM-<pk>` | prefix per organization (`Organization.lead_prefix`); still derived from the global pk (no counters, no collisions, existing ids unchanged) |

### 2.5 Lead ID decision
Growwex keeps prefix **KM** so every existing Lead ID, Google Sheet row (`Lead ID` match key) and n8n workflow keeps working. Other organizations get their own prefix. Trade-off: ids are globally increasing, so an organization sees gaps (and could infer platform volume). Accepted for safety; per-organization sequences would risk id reuse and Sheet mismatches.

## 3. Migration sequence (every step additive until step F)
| Step | What | Reversible? | Gate before the next step |
|---|---|---|---|
| 0 | Preconditions: your local Django results green; staging DB = restored copy of a fresh production backup; `01_pre_counts.sql` and `02_pre_checksums.sql` saved as `before.txt` | n/a | backup restored and counted identically |
| A (`0033`) | create `Organization`, `OrganizationMembership` | yes (drop tables) | counts unchanged |
| B (`0034`) | add **nullable** `organization` FK + index to the 41 tables. Rule: if the largest table is < ~1M rows use plain `AddField`; otherwise add the constraint `NOT VALID`, validate in a separate transaction | yes (drop columns) | `makemigrations --check`; old code still runs (columns nullable) |
| C (`0035`, data) | create **Growwex** (`lead_prefix=KM`); backfill every row in batches of 5,000 by primary-key range, per table, idempotent and resumable (`WHERE organization_id IS NULL`); create one membership per user; per-org `Setting`/`WebhookConfig`/`WhatsAppConfig` | yes (set the column back to NULL; no other data touched) | `01` counts identical; `02` fingerprints identical (it ignores `organization_id`); `03` and `04` return **0 rows** |
| D (code release 1) | scoped managers, middleware, jobs, APIs with `TENANCY_MODE=shadow`; new rows get the org from context; reads unchanged | yes (previous release works: columns nullable) | staging soak: zero shadow violations on the full suite and a manual pass |
| E (code release 2) | `TENANCY_MODE=enforce`; per-org API keys; Django admin locked; caches re-keyed | yes (flip back to `shadow`) | cross-tenant test matrix green; production soak |
| F (release 3, **needs your explicit approval**) | `organization_id` NOT NULL (via validated `CHECK ... NOT VALID` then `SET NOT NULL`); create the new per-org unique indexes `CONCURRENTLY`, then drop the old global uniques; composite indexes `(organization_id, ...)` | partially (restoring the old unique indexes is possible but only while no second organization has colliding values) | only after a full release cycle in enforce mode |
Only step F touches existing constraints, and it only runs after your approval; A-E never delete or rewrite an existing column or row.
Deployment note: `build.sh` runs `migrate` on every Render build, so a data migration would hit production the moment a build starts. For steps B and C: run them manually from the Render Shell after the backup, on a branch/service that does not auto-run them, or add an explicit gate (to be decided with you; `build.sh` is not changed in this plan).

## 4. Validation (see RUNBOOK for commands)
Before and after **every** step: `01_pre_counts.sql` diff (only the intended tables change), `02_pre_checksums.sql` diff (zero changes), `03_relationship_integrity.sql` (0 orphans), after C also `04_post_backfill_checks.sql` (0 NULL organizations, 0 cross-organization relationships, 0 users without membership). Plus: the full Django suite, the n8n workflow harness, and a staging walkthrough of Lead create -> sync -> Sheet colour -> WhatsApp inbound -> attendance.

## 5. Tests that must exist before enforce mode (now written: tenancy/tests_isolation.py, tests_platform.py, tests_reaudit.py, tests_guard.py)
* **Two-organization fixtures** (Growwex + a second org) used by every test below.
* One cross-tenant test per model (list/get/update/delete), per **58 id routes** (org B -> org A object = 404), per API endpoint (wrong key, other org's ids), webhook org resolution (unknown number, wrong signature, replay), exports and deferred downloads, import uploads, cache keys (no cross-org hit), jobs/commands (context set from the row; missing context raises), `bulk_create`/`update` guards, `User` scoping (51 sites), Django admin lockout, `is_superuser` is not cross-org, Lead ID prefix, per-org `Setting`, unique-constraint behaviour per org.
* Migration tests: migrate a fixture with real-shaped rows, assert counts/fingerprints, reverse the step, re-run (idempotent), resume after interruption.
* CI guard: forbidden-pattern script (`all_orgs`, `_base_manager`, raw SQL, `.objects` on tenant models outside the allow-list) and the scanner diff (`scan_query_sites.py`: tenant sites without a scoped path = 0).

## 6. Rollback
See RUNBOOK section 5. Principle: steps A-E are reversible without data loss and the previous code release keeps running at every step before F, so rollback is "stop, restore the previous release, optionally set the new columns back to NULL". A verified backup exists before B.

## 7. Risks and open questions (need your input or measurement)
1. **Row counts / table sizes are unknown** (decides plain vs `NOT VALID` migration): run `01_pre_counts.sql` on production (read-only).
2. Render PostgreSQL plan, version, and connection limit (affects RLS and migration timing).
3. **Which existing user is the platform owner** (becomes a `PlatformOwner` in Phase 3; today every superuser is just a Growwex top admin).
4. Existing superusers keep their in-org power but lose any access to the Django admin once it is locked; confirm that is acceptable.
5. Ids stay globally increasing (see 2.5).
6. Usernames stay globally unique in v1 (a second organization cannot reuse a username); org-scoped login can come later.
7. The three sample n8n workflows and the Google Sheet are single-company; per-organization routing is Phase 7 and must be coordinated with the Apps Script URL / Sheet ids (rotate the Apps Script URL when onboarding the second organization).

## 8. Explicitly not part of Phase 2
Super Admin UI/MFA, subscriptions/billing/Razorpay, ERP, payroll/revenue ledger, Telegram, AI agents, tenant-aware n8n workflow rewrite. Phase 2 is the isolation foundation only.

## 9. Reconciliation: plan steps vs the migrations that actually exist
| Plan step | Actual migration(s) | State |
|---|---|---|
| A. tenancy tables | `tenancy 0001_initial` | implemented, rehearsed on PostgreSQL |
| B. nullable `organization` on every tenant table | `crm 0033_tenancy_nullable_org`, `engage 0003_tenancy_nullable_org` (41 tables; state-only manager/option changes) | implemented, rehearsed |
| C. Growwex + backfill + memberships + Platform Owner + default packages | `tenancy 0002_backfill_growwex` (5,000-row batches, idempotent, reversible) | implemented, rehearsed (305,869 rows) |
| (added) platform settings | `tenancy 0003_platform_settings` | implemented |
| (added) Lead ID prefix unique + locked | `tenancy 0004_unique_lead_prefix` | implemented |
| F-lite. global unique -> per-organisation unique | `crm 0034_tenancy_per_org_uniques`, `engage 0004_tenancy_per_org_uniques` | implemented and rehearsed; **needs the owner's approval before any production run** |
| F. `organization_id` NOT NULL, FK validation | **not written** | deliberately not done |

Differences from the design text: `TENANCY_MODE` defaults to `enforce` (design said `off` first; roll back with the env var `TENANCY_MODE=off`); organisation roles use `org<ID>:crm-role:<key>` Group names for every organisation except Growwex, which keeps `crm-role:<key>`; the Lead ID stays `<PREFIX>-<pk>` with the global primary key (never renumbered); PlatformOwner is a separate table.
Unique values that stayed GLOBAL on purpose: device/session token hashes, `BackgroundJob`/`ImportBatch` codes, WhatsApp `wamid`, usernames and e-mail addresses (v1 rule).
