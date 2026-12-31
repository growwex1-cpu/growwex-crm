> **SUPERSEDED** by `PHASE2_FINAL_VERIFICATION_REPORT.md` and `PHASE2_SECURITY_REAUDIT.md` (the numbers below describe the first implementation pass: 92 tests, SQLite only).

# Phase 2: automated security test report

Run locally (SQLite). Command: `TENANCY_MODE=enforce python manage.py test tenancy --settings=kota_money.settings_test` -> **92 tests, OK (superseded: the suite now has 117 tests, see PHASE2_FINAL_VERIFICATION_REPORT.md)**.
The isolation tests run WITHOUT the default Growwex context used by the legacy suites (`tenancy_no_default_org = True`): the organisation of a
request can come only from the signed-in user's membership.

## Requirement -> proof
| Requirement | Test(s) |
|---|---|
| Org A cannot access Org B's leads | `CrossTenantHttpTests.test_lead_routes`, `test_search_cannot_find_other_org_rows`, `test_lead_and_contact_lists_never_show_other_org_rows`, `ManagerScopingTests.*` |
| ...contacts / segments | `test_contact_routes`, `test_segment_routes`, `FullIdRouteSweepTests.test_lazy_panels_and_followups` |
| ...users | `test_staff_routes_cannot_touch_another_organisations_user`, `test_staff_list_shows_only_own_organisation`, `ManagerScopingTests.test_org_users_only_returns_members` |
| ...exports / downloads | `test_exports_contain_only_own_organisation`, `WebhookAndJobIsolationTests.test_deferred_export_download_is_only_for_the_owning_organisation`, `test_jobs_and_imports_are_scoped` |
| ...files | `UploadIsolationTests` (per-org directory, forged path / outside-root refused) |
| ...integrations | `ApiKeyAndDeviceTests`, `FullIdRouteSweepTests.test_webhook_configs_by_key`, `OrgAdminDashboardTests.test_admin_b_cannot_revoke_or_see_org_a_keys` |
| Cross-tenant API requests denied; object-id bypass impossible | `FullIdRouteSweepTests` (every id-bearing route family), `test_bulk_actions_ignore_other_organisations_ids`, `ApiKeyAndDeviceTests.test_body_cannot_name_another_organisation` |
| Org admins cannot reach platform management | `PlatformAccessControlTests.test_every_platform_url_is_closed_to_non_owners`, `test_org_admin_cannot_create_organisations_or_change_packages`, `PlatformAccessTests.*` |
| Only the exclusive Platform Owner manages organisations | same + `PlatformAccessTests.test_staff_or_superuser_flags_alone_do_not_open_admin_or_console` |
| Django /admin/ only for PlatformOwner | `test_django_admin_is_closed_to_org_admins_even_for_their_own_data`, `test_platform_owner_reaches_console_and_admin`, legacy `tests_exclusive_super_admin` (updated) |
| Last Platform Owner protected | `test_last_platform_owner_cannot_be_removed_or_deactivated` |
| Switching only server-side + audited | `test_session_workspace_value_is_ignored_for_normal_users`, `test_url_parameters_cannot_switch_organisation`, `test_workspace_switch_is_owner_only_and_audited` |
| Background jobs | `test_background_job_runs_in_the_organisation_of_its_row`, `test_job_without_an_organisation_is_refused_in_enforce_mode`, `ThreadContextTests.*`, `test_lead_sync_drain_runs_once_per_active_organisation` |
| Webhooks | `WebhookAndJobIsolationTests` (routing by phone id, foreign-signature rejected, unknown discarded + audited, mixed payload refused, verify-token handshake, env secrets only for Growwex) |
| Management commands | `test_management_command_runs_once_per_organisation_with_context` |
| Cache keys | `CacheKeyTests` |
| Lead ID prefix per organisation (KM preserved) | `test_lead_id_prefix_comes_from_the_leads_organisation`, smoke script |
| Fail-closed behaviour / cross-org writes | `ManagerScopingTests.test_no_context_fails_closed`, `test_writes_cannot_cross_organisations`, `test_bulk_create_is_stamped_and_guarded` |
| Unscoped access only where allow-listed | `tests_guard.GuardTests` |
| Wizard, lifecycle, subscriptions, limits | `tests_platform.py` (34 tests) |

## Migration safety
- `scripts/tenancy/rehearse_migration.py`: 8/8 PASS (counts + per-row fingerprints identical, 0 NULL organisations, one Growwex org with prefix KM, every user a member, Platform Owner created, PKs unchanged, backward migration restores the snapshot, forward again idempotent).
- `scripts/tenancy/smoke_existing_growwex.py`: ALL PASS (a migrated legacy database works over HTTP in enforce mode: sign-in, pages, KM-id search, n8n legacy key, no lockout of the Super Admin).

## Existing suite under TENANCY_MODE=enforce
Every `crm.tests_*` module and `engage` was run. Result: no failure beyond those that also fail on the original commit `7eee232`:
`tests_exclusive_super_admin` (2), `tests_roles_permissions` (1), `tests_navigation` (1), `tests_hardening_ops` (2), `tests_reliability` (2),
`tests_automation_api` (3), `engage.tests` (1), `engage.tests_dashboard` (4), and 16 in `tests_error_pages` / `tests_staff_credentials` /
`tests_requirements_upgrade` / `tests_auth_email_regression` / `tests_performance`. These are pre-existing and unrelated to tenancy; they were not modified.

## Not covered
PostgreSQL; real-browser UI; load behaviour with many organisations; a second WhatsApp organisation against live Meta; ERP (no code).
