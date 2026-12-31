# Phase 1 merge report: queue-fix (primary) + v3 performance

Base for the three-way merge: the **original `growwex-crm.zip`** (git history intact) was the common ancestor of both
uploads (verified: the performance project differs from it in 32 files + 20 new; the queue-fix project in 23 files + 24 new).
Method: files changed on one side only were taken from that side; the 4 files changed on both sides went through
`git merge-file` (queue = ours, original = base, performance = theirs).

## Result
| Group | Files | Decision |
|---|---|---|
| Changed only in performance | 28 | taken from performance (cache_utils, filters, importer, jobs, signals, ops/shared, views_contacts, templates: base, dashboard, all_leads, my_leads, contact_list, lead_table, pagination, bulk_bar, auth_base, engage/base_engage; static: dashboard.js, responsive_tables.js, upgrade.css; tests: performance, hardening_ops, automation_api, staff_credentials; requirements.txt (+optional redis)) |
| New in performance | 20 | added (list_rows.py, perf_audit command, lazy_widgets.js, load_more.js, lead_rows / _contact_rows / dashboard widget partials, scripts/perf/*, docs/performance/*) |
| Changed only in queue-fix | 19 | kept (lead_sync, auth_tokens, n8n_integration, models, settings_store, ops analyzer/metrics/limits/middleware, views_admin, views_ops, process_lead_sync, settings.html, style.css, ...) |
| New in queue-fix | 24 | kept (webhooks, webhook_urls, views_integrations, error_views, request_context, ops/sync_health, migrations 0031-0032, error template, integrations template/js, tests, docs) |
| Changed in both (3-way) | 4 | `urls.py`, `views.py`, `kota_money/settings.py`: merged cleanly. `ops/workload.py`: 3 conflicts resolved (below) |

### Conflict resolution (`crm/ops/workload.py`)
1. `BACKGROUND_ROUTES`: **performance** version (adds `dashboard_widget` and the three `api_automation_*` routes, which perf also removed from the interactive list: the two hunks are consistent). Verified the four route classes stay disjoint.
2. Interactive list: performance version (same reason).
3. 503 body: **queue-fix** version (uses the new branded `busy_response`).

### Deliberate deviations (reviewed, not blind copies)
* **`.gitignore`**: performance's is 8 lines and drops security rules (`.env.*`, `*.pem`, `*.key`, credential JSON, `.mcp.json`, `*.sqlite3`, dumps). **Original kept.**
* Performance deleted `db.sqlite3` and `templates/auth/password_reset_{email,subject}.txt`: **not applied** (nothing was deleted). `db.sqlite3` is an old local dev DB (2 users, 1 lead, migration state 0004; not production) that is tracked in git; recommended: `git rm --cached db.sqlite3` yourself.
* **Live Lead Sync workflow adopted.** The uploaded `Kota Money Work Automation - Final Lead Sync (14).json` is newer than the repo copy (adds `Is Webhook Test?` guard, wait-before-purge, colour retry). It replaces `n8n_workflows/kota_money_lead_sync.updated.json`; the pinned wiring assertion in `scripts/test_n8n_workflows.js` was updated to the live wiring (intent kept: moved-tab purge, colour, test events never reach Sheets/Gmail/WhatsApp).
* The other uploaded exports (Sync Health, Follow-ups, Error Notifier, Auth E-mail, WhatsApp gateway) embed your real CRM URL / e-mail addresses / credential ids; the repo's placeholder templates were **kept** and the differences are listed in IMPLEMENTATION_STATUS.md.
* Fixes to my own earlier work found by the merged checks: the four `webhook_*` routes were not classified in `workload.py` (now classified); `webhook_test_event_guard.json` moved from `n8n_workflows/` to `docs/n8n/` (it has no trigger by design and failed the workflow checker).
* `.mcp.json` (local tooling config, env-var references only) is excluded from the deliverable.

## Verification actually executed (no Django available in the sandbox)
| Check | Result |
|---|---|
| `compileall` crm, engage, kota_money, scripts, tests_standalone | OK |
| Unresolved merge markers | none |
| Migration graph (static): crm 32 linear, single leaf 0032; engage 2; no missing deps / duplicate numbers | OK |
| `tests_standalone` python (catalog 32, migration-0029 5, sync-health 13, webhook-url 13) | 63 passed |
| `scripts/test_n8n_workflows.js` | 58 passed, 0 failed |
| `scripts/perf/test_frontend_logic.js` | 22 passed, 0 failed |
| `tests_standalone/test_search_parity.js` (after generating fixture) | OK: 1144 scores + 26 rankings identical |
| `scripts/static_consistency_check.py` | OK |
| `scripts/check_names.py` | OK |
| `scripts/static_checks.py` | had 13 false failures, **identical in the original and both uploads** (it did not resolve `engage:` namespaced URLs); fixed in session 2 -> PASS |
| **Django system check, `migrate`, all Django test suites (incl. perf and queue-fix suites)** | **NOT EXECUTED: Django cannot be installed here (no network)** |

Run locally before anything else: `python manage.py check`, `python manage.py makemigrations --check --dry-run`, `python manage.py test --settings=kota_money.settings_test`.
