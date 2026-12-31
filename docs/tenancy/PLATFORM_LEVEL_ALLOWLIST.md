# Platform-level (unscoped) code allow-list

Every use of `.all_orgs`, `platform_scope`, `platform_level`, `platform_command`, `._base_manager` or raw SQL outside tests/migrations/`tenancy/` must be listed here with a reason. `scripts/tenancy/guard_forbidden_patterns.py` fails CI otherwise. Adding a line here is a security-review event.

| File | Patterns | Why it is safe |
|---|---|---|
| `crm/auth_tokens.py` | platform_scope | signed-link pages are anonymous: reads only the organisation id of one hashed token, then the page runs inside it |
| `crm/calling_api.py` | all_orgs, platform_scope | Android pairing: the pairing code is the credential; resolves the device's organisation, ambiguous codes are refused |
| `crm/deferred.py` | platform_scope | queue maintenance across organisations (purge expired export bytes, recover stuck jobs); the audit row is written inside the job's own organisation |
| `crm/jobs.py` | all_orgs, platform_scope | background-job queue: claim/reap across organisations; execute_job then runs each job INSIDE the organisation stored on its row |
| `crm/lead_sync.py` | all_orgs, platform_scope | reads only the owning organisation id of a lead to pick its Lead ID prefix; the drain thread lists active organisations and then drains each INSIDE its own context |
| `tenancy/management/commands/backfill_null_organizations.py` | platform_scope | recovery tool: assigns only NULL-organisation rows (dry run by default) |
| `crm/management/commands/create_initial_superuser.py` | platform_scope | bootstrap of the first Super Admin / Platform Owner |
| `crm/management/commands/diagnose_auth_email.py` | platform_scope | auth e-mail diagnostics (pre-authentication, global by nature) |
| `crm/management/commands/ops_diagnose.py` | platform_scope | platform diagnostics command (read-only reliability report) |
| `crm/management/commands/ops_inventory.py` | platform_scope | platform diagnostics command |
| `crm/management/commands/ops_kill_switch.py` | platform_scope | platform operations switch |
| `crm/management/commands/perf_audit.py` | platform_scope, raw_sql | query profiling (EXPLAIN) command |
| `crm/management/commands/promote_super_admin.py` | platform_scope | recovery command; the body then runs inside the target user's organisation |
| `crm/management/commands/reap_stalled_jobs.py` | platform_scope | queue maintenance across organisations |
| `crm/management/commands/retry_auth_emails.py` | platform_scope | pre-authentication e-mail retry queue (global by nature) |
| `crm/management/commands/run_jobs.py` | platform_scope | worker: claims jobs across organisations, each runs in its own organisation |
| `crm/management/commands/show_super_admins.py` | platform_scope | lists the platform's Super Admin |
| `crm/management/commands/verify_staff_emails.py` | platform_scope | platform maintenance command |
| `crm/ops/metrics.py` | raw_sql | database pressure gauges (system views, SELECT 1), no tenant data |
| `crm/rbac.py` | platform_scope, raw_sql | post_migrate seeding loops over organisations; schema-state introspection (no tenant rows) |
| `crm/super_admin_guard.py` | all_orgs | exclusive Super Admin is a platform-wide invariant (one Super Admin on the whole platform) |
| `crm/views_ops.py` | raw_sql | health probe: SELECT 1, no tenant data |
| `engage/views_whatsapp.py` | all_orgs, platform_scope | webhook entry: derives the organisation from phone_number_id / WABA id / verify token BEFORE any tenant work; processing then runs in that organisation |
