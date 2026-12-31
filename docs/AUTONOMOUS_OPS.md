# Autonomous Operations in Growwex CRM (integration guide)

This integrates the Reliability Manager that was built for the Kota Money CRM (`crm/ops/*`, `crm/resilience.py`,
`crm/deferred.py`). It is an **integration, not a rewrite**: the source logic is unchanged apart from the adaptations
listed below. Design details: `AUTONOMOUS_OPS_ARCHITECTURE.md`, `RELIABILITY_MANAGER.md`, `OPS_LOAD_MANAGEMENT.md`.

## Rollout order (nothing automatic is on by default)
1. Deploy. Measurement and the admin page are on (`OPS_ENABLED`), everything else that changes behaviour is off:
   `OPS_AUTO_ANALYZE=0`, `OPS_AUTO_MITIGATION=0`, `OPS_AI_ENABLED=0`. Open **Administration > Operations** (`/ops/`).
2. Run `python manage.py ops_inventory --check` and `python manage.py ops_diagnose --no-ai`; read the findings for a few days.
3. Set `OPS_AUTO_ANALYZE=1` (diagnostics only). Later, if you trust it, `OPS_AUTO_MITIGATION=1`.
4. Fast off switch without redeploy: `python manage.py ops_kill_switch on` or the button on `/ops/`.
   `OPS_KILL_SWITCH=1` is the deploy-level switch an admin cannot clear from the app.

## What was changed in existing Growwex files
| File | Change |
|---|---|
| `kota_money/settings.py` | `OpsMiddleware` after WhiteNoise; `OPS_*` and `CRM_JOBS_MODE` settings. Source defaults for auto analysis/mitigation (on) were changed to **off**. |
| `kota_money/settings_test.py` | Deterministic ops overrides for tests. |
| `crm/cache_utils.py` | Hit/miss stats, stampede protection, report TTL multiplier hook (`bi_reports` namespace included). |
| `crm/jobs.py`, `crm/services.py` | Stall detection/reaping, worker claiming, deferred-export branch; `CRM_JOBS_MODE=worker` keeps jobs queued for `manage.py run_jobs`. Default `thread` = previous behaviour. Role checks untouched. |
| `crm/n8n_integration.py`, `crm/lead_sync.py` | Circuit breaker, retry budget, jitter, (connect, read) timeout. Events always stay in the durable queue. |
| `crm/views_contacts.py` | Lead/contact exports queue instead of failing under pressure; concurrency limit; stalled-job display; creator-or-admin download with per-kind export permission re-check. |
| `crm/views_reports.py`, `crm/views_staff_attendance.py` | Same concurrency guard on the in-memory report and attendance exports (Growwex-specific addition). |
| `crm/urls.py`, `templates/base.html` | `/ops/`, `/healthz/`, export download route; admin-only nav link. |

No model changes and no migration.

## Growwex-specific adaptations
* **Permissions:** the dashboard and every control are `admin_required` (admin-level staff or Super Admin), POST + CSRF, allow-listed names only.
* **Workload classes:** inbound `whatsapp_webhook`, attendance and follow-up writes are CRITICAL (never deferred); `reports`, `reports_export`, `bi_data`, lead/contact exports are HEAVY (GET only, only while the audited "defer heavy requests" mitigation is active); everything else is INTERACTIVE. A test fails when a route has no class.
* **WhatsApp / n8n health:** the dashboard and analyzer read the `engage` forward outbox (pending, failed/unconfirmed, oldest due age) **read-only**. Delivery and retry logic of the forwarder is unchanged. The n8n circuit breaker covers lead sync.
* **Inventory** walks the root URLconf and both project apps (`crm`, `engage`).

## Explicitly NOT in this phase
Automatic query optimisation, priority scheduling, automatic cache-candidate discovery, automatic index changes, machine learning, broad lazy loading.

## Tests
`crm.tests_hardening_ops`, `crm.tests_hardening_autonomy`, `crm.tests_reliability` (ported from the source) and `crm.tests_ops_growwex` (new):
`python manage.py test --settings=kota_money.settings_test`

**Status:** the integration was assembled where Django could not be installed, so these tests had not been executed when this
document was written. Run the full suite, plus `scripts/static_checks.py` (13 pre-existing `engage:` URL-name warnings are
a known limitation of that script and also occur on the untouched project), before deploying.
