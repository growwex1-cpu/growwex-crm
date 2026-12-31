# Changelog

## Unreleased (feature/saas-phase1-merge)
### Added (planning, no behaviour change)
- docs/tenancy/: tenant migration plan, measured query-site inventory, backup/migrate/validate/rollback runbook, read-only validation SQL; scripts/tenancy/ generators (read-only).
### Fixed
- scripts/static_checks.py now resolves namespaced `engage:` URLs (13 false failures removed).
### Merged
- Combined `growwex-crm-queue-fix` (primary) with `Growwex_CRM_v3_performance` via a three-way merge against the original: lazy dashboard widgets, "load more" lists, shared-cache invalidation (optional Redis), perf audit tooling. Details: docs/MERGE_REPORT.md.
### Changed
- `crm/ops/workload.py`: n8n automation routes and `dashboard_widget` classified as background work; webhook admin routes classified; 503 uses the branded page.
- `n8n_workflows/kota_money_lead_sync.updated.json`: replaced by the live export (webhook-test guard, wait before old-row removal, colour retry); wiring assertion updated.
- `docs/n8n/webhook_test_event_guard.json` moved out of the scanned `n8n_workflows/` folder.
### Kept (deliberately not taken from the performance branch)
- Original `.gitignore` (the shorter one drops secret-file rules); no file deletions.
### Earlier in this branch (queue/webhook work)
- Multiple n8n webhooks (Settings -> Integrations), lead-sync queue worker, heartbeat, dashboard diagnosis, request ids, branded 503/500 pages, add-lead sync off-request. See docs/N8N_INTEGRATIONS.md and docs/QUEUE_AND_BUSY_FIX.md.
