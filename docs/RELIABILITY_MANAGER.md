# Reliability manager — what runs automatically, configuration, deployment and rollback

Applies to the existing Growwex CRM (no new project, no multi-tenant model). **None of this has been run against Django
by its author** (no Django in the authoring environment): run the test commands in the implementation report before relying on it.

## 1. What runs automatically (no human needed, bounded, audited, reversible)
| Capability | Trigger | Action | Limits / guards | Undo |
|---|---|---|---|---|
| Passive measurement | every request | latency, errors, queries, SQL shapes (10 % sampling) | bounded buffers | `OPS_ENABLED=0` |
| Analysis | every `OPS_ANALYZE_INTERVAL_SECONDS` (300 s) while the app has traffic; **one instance per interval** (shared claim) | findings with warning/critical/**recovery** thresholds (hysteresis) | ≤ 12 events/hour, cooldown per finding | `OPS_AUTO_ANALYZE=0` |
| Lengthen report cache | p95 critical/warning on a cached report route, confirmed in 2 consecutive runs | TTL × policy multiplier on 2 admin cache namespaces | 10 min, cooldown 30 min, ≤ 3 automatic actions/day | expiry, early rollback on recovery or if measured *worse* |
| Defer heavy read-only requests | p95/memory/DB latency **critical** or DB connections high, 2 confirmations | heavy GET/HEAD get 503 + Retry-After except 1 in N; **exports are queued instead** | 5 min, fair share, writes/logins/lead creation/call sync/attendance never touched | expiry, early rollback, kill switch |
| Gradual recovery | the deferral ends | admission ramps 40 % → 55 % → 70 % → 85 % → 100 % (1 min stages) and queued exports are released at the same rate | `OPS_RECOVERY_STEPS`, `OPS_RECOVERY_STEP_SECONDS` | `OPS_RECOVERY_STEPS=0` |
| Circuit breaker (n8n, which carries Google Sheets + WhatsApp) | 5 consecutive timeouts/connection errors/408/425/429/5xx | calls pause; events stay in the durable queue **without consuming retry attempts**; one half-open probe after the pause (30 s, doubling to 10 min, ±20 % jitter), shared across instances | 4xx never opens it | `OPS_CIRCUIT_BREAKER_ENABLED=0`, admin "Reset circuit" |
| Retry budget + jitter | every retry of a failed lead-sync event | max 30 retries/minute across instances; every backoff ±20 % | first attempts are never budgeted; skipped retries stay queued untouched | `OPS_RETRY_BUDGET_ENABLED=0`, `OPS_RETRY_JITTER=0` |
| Deferred export queue | export requested while under pressure | stored as a durable job, built later with the user's CURRENT permissions, downloadable by owner/admin for 24 h | ≤ 20 queued overall, ≤ 2 per user, ≤ 8 MB compressed; refused with an explicit 503 when full | `OPS_DEFERRED_EXPORTS=0` |
| Job recovery | interrupted export (no heartbeat 10 min) | re-queued up to 2 times, then marked failed. Other job kinds are **never** re-run automatically (not all are idempotent); they are marked failed after `CRM_JOB_REAP_MINUTES` | | |
| Worker health | `run_jobs --loop` writes a heartbeat every 15 s | `worker_down` finding when jobs wait and the heartbeat is stale | | |
| Kill switch | admin button / `ops_kill_switch on` (instant, all instances within 5 s) or env `OPS_KILL_SWITCH=1` | **every** automatic behaviour above stops; measurement continues; queued exports still run | | `ops_kill_switch off` |

## 2. What still needs an external permission or a human (never done by the app)
Render plan/instance-size/instance-count changes (needs a Render API key and your authorisation; the app has neither) · database plan or connection-limit
changes · schema changes/migrations · deleting data · source or business-logic changes · secrets/environment changes · deployments · host-level CPU/disk
quotas (the app only sees what its container exposes: cgroup memory, its own disk, load average; Render's dashboard metrics or API are the source of truth).
If a hard limit is reached anyway, the app degrades (defers heavy reads, queues exports, pauses n8n, keeps writes) and raises a **critical finding + escalation banner**
on `/ops/`; someone must still raise the plan or fix the cause.

## 3. Environment variables (Render → Environment). All are optional; shown with their defaults.
| Variable | Default | Meaning |
|---|---|---|
| `OPS_KILL_SWITCH` | 0 | 1 = all autonomous behaviour off (deployment-level; the app cannot clear it) |
| `OPS_AUTO_ANALYZE` / `OPS_AUTO_MITIGATION` | 1 / 1 | periodic analysis / allow-listed automatic actions |
| `OPS_ADMISSION_CONTROL` | 1 | per-request deferral + ramp of heavy GETs |
| `OPS_CONFIRMATIONS` | 2 | consecutive runs required before an automatic action |
| `OPS_SHED_SECONDS` | 300 | length of one deferral |
| `OPS_RECOVERY_STEPS` / `OPS_RECOVERY_STEP_SECONDS` | 4 / 60 | gradual recovery |
| `OPS_SHARED_CACHE_SECONDS` | 5 | how long an instance reuses shared state (max delay for another instance to see a change) |
| `OPS_CIRCUIT_BREAKER_ENABLED`, `OPS_CB_FAILURE_THRESHOLD` | 1, 5 | breaker |
| `OPS_RETRY_BUDGET_ENABLED`, `OPS_RETRY_BUDGET_PER_MINUTE` | 1, 30 | retry budget |
| `OPS_DEFERRED_EXPORTS`, `OPS_DEFERRED_MAX_QUEUE` | 1, 20 | deferred exports |
| `OPS_MAX_CONCURRENT_EXPORTS` | 3 | exports built at once per process (0 = unlimited) |
| `OPS_SLOW_REQUEST_MS`, `OPS_QUERY_SAMPLE_RATE` | 2000, 0.1 | slow-request log, SQL-shape sampling |
| `CRM_JOBS_MODE` | thread | `worker` = bulk jobs and deferred exports are executed by `run_jobs` (needs a Render Background Worker) |
| `CRM_JOB_REAP_MINUTES` | 60 | silent jobs are marked failed after this |
| `DB_CONNECT_TIMEOUT`, `DB_STATEMENT_TIMEOUT_MS`, `DB_LOCK_TIMEOUT_MS`, `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS` | 10 s, unset, unset, unset | PostgreSQL protection (suggest 30000 / 5000 / 60000 after checking your slowest legitimate query) |
| `THROTTLE_ENABLED` | 1 | login / device-pairing brute-force throttle |
| `OPS_AI_ENABLED`, `OPS_AI_MODEL`, `OPS_AI_API_KEY` | off | advisory AI text only; never in the request path |

## 4. Render configuration (I could not see your Render dashboard; this repo has only `build.sh`)
* **Web service** — Build: `./build.sh` (already runs collectstatic, migrate, create_initial_superuser). Suggested Start command:
  `gunicorn kota_money.wsgi:application --workers 2 --threads 4 --timeout 60 --graceful-timeout 30 --max-requests 1000 --max-requests-jitter 100`
  (keeps a stuck request from holding a worker forever and recycles workers; check your current command first). Health check path: `/healthz/`
  (the app redirects HTTP→HTTPS: verify the probe follows it, otherwise leave the probe on `/login/`).
* **Database connections** — with `CONN_MAX_AGE=600` each gunicorn thread keeps one connection: `instances × workers × threads + ~5` (cron/worker/migrations)
  must stay below your Render Postgres plan's `max_connections`. The reliability manager reports `db_connections_high` at 80 % but cannot raise the plan.
* **Cron job (existing recommendation)** — `python manage.py process_lead_sync` every minute; plus `auto_end_attendance`, `monitor_staff_activity`, `purge_soft_deleted_contacts` as documented earlier.
* **Optional Background Worker** (separate paid service) — `python manage.py run_jobs --loop`, and set `CRM_JOBS_MODE=worker` on BOTH web and worker. Without it jobs run in
  web-process threads (previous behaviour) and deferred exports are started by the page the user is waiting on, by the periodic analysis and by `reap_stalled_jobs`.
* **Multiple instances** — all coordination (kill switch, mitigation flags, confirmations, cooldowns, breaker, retry budget, analysis lock, worker heartbeat) is stored in the
  existing `Setting` table, so instances agree. The default cache is still per-process (metrics, throttle counters, policy cache are approximate per instance).

## 5. Migration, deployment and rollback
* **Database:** no model or migration change in this release (state lives in the existing `Setting` table under keys `ops:*`). `python manage.py migrate` is a no-op;
  `makemigrations --check` should report no changes — verify before deploying.
* **Deploy:** run the tests locally (implementation report §4), deploy to a staging service first if you have one, watch `/ops/` for an hour.
* **Fast safety valve (no redeploy):** `python manage.py ops_kill_switch on` or the button on `/ops/`; per feature: the env switches above.
* **Rollback:** redeploy the previous ZIP. Leftover `ops:*` rows are harmless; remove with `python manage.py shell -c "from crm.models import Setting; Setting.objects.filter(key__startswith='ops:').delete()"`.
  Queued/prepared exports are ordinary `BackgroundJob` rows; unfinished ones simply stay queued/failed after a rollback.
