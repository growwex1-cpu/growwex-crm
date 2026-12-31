# Operations: diagnostics, load protection and durable jobs

Everything here is **opt-in or inert by default**, needs **no new service and no new database table** (events go to the
existing Audit Log), and can be switched off without touching CRM features.

## What it does

| Part | Default | What it does |
|---|---|---|
| Request metrics + `X-Request-ID` (`crm/ops/middleware.py`) | **on** (`OPS_ENABLED`) | Times every request, counts SQL queries and DB time (never the SQL text), keeps the last 2,000 samples in memory, logs requests slower than `OPS_SLOW_REQUEST_MS` (route name only - no query string) and adds a correlation id header. |
| Rule engine (`crm/ops/analyzer.py`) | on (when run) | Pure rules over a snapshot: p95 latency, 5xx rate, queries per request (N+1 hint), DB-bound requests, memory/disk/CPU, database latency/reachability, stalled/queued jobs, stalled imports, lead-sync backlog. Thresholds are `OPS_*` settings. |
| Diagnostics page `/ops/` (admin only) | on | Shows the snapshot, findings, recent events, the allow-listed mitigations and lets an admin run diagnostics, apply or roll back a mitigation. |
| Background analysis | **off** (`OPS_AUTO_ANALYZE=1`) | At most one run per `OPS_ANALYZE_INTERVAL_SECONDS` per web process, in a short-lived thread. Events are written once per cooldown and at most `OPS_EVENTS_PER_HOUR_MAX` per hour (read from the DB, so it holds across workers). |
| Automatic mitigation | **off** (`OPS_AUTO_MITIGATION=1`) | The only action is `extend_report_cache` (multiplies the TTL of the admin analytics caches by `OPS_TTL_MULTIPLIER` for `OPS_MITIGATION_SECONDS`). It expires by itself, is rolled back early when metrics recover, has a cooldown and a daily cap, and every application/rollback is an Audit Log entry. Data changes still invalidate the cache immediately in the same process. |
| AI advice | **off** (`OPS_AI_ENABLED=1` + env `OPS_AI_MODEL` + `OPS_AI_API_KEY`) | Sends aggregated numbers and route names only, with a hard timeout and a daily call budget, and stores the reply as **advisory text**. It is never parsed or executed. Provider failure = deterministic findings only. |
| Export concurrency guard | **on, 3** (`OPS_MAX_CONCURRENT_EXPORTS`, 0 = off) | At most N lead/contact exports being *built* at once per process; others get `503` + `Retry-After: 30`. |
| Login / pairing throttle | **on** (`THROTTLE_ENABLED`) | 10 failed sign-ins per client+username per 15 min; 30 failed pairing-code lookups per client per 10 min. Fails open if the cache is down. |
| Job liveness | on | Jobs with no heartbeat for 15 min are shown as stalled; after `CRM_JOB_REAP_MINUTES` (60) they are recorded as failed (never re-run). `python manage.py reap_stalled_jobs`. |
| Durable job worker | **off** (`CRM_JOBS_MODE=worker`) | Big jobs stay queued in the database and `python manage.py run_jobs --loop` executes them; claims are atomic. Needs one extra process (see cost). |
| DB timeouts | connect 10 s; others **off** | `DB_STATEMENT_TIMEOUT_MS`, `DB_LOCK_TIMEOUT_MS`, `DB_IDLE_IN_TRANSACTION_TIMEOUT_MS`, `DB_CONNECT_TIMEOUT` (PostgreSQL only). |
| `/healthz/` | on | Public liveness + DB check (`{"status":"ok"}` / 503) for the hosting health probe. |

## What it can never do
No code, schema, secret, environment-variable or deployment change. No arbitrary SQL or shell. Nothing from request data
or from the AI reply reaches `actions.apply`, which accepts only names in `actions.ALLOWED`.

## Honest limits
* Request metrics are **per worker process**; with several workers the page shows the one that served it. Events/budgets
  are shared (database). A shared cache (database/Redis cache backend) makes mitigation flags and throttling exact across workers;
  the default per-process cache makes them approximate (documented in `crm/throttle.py`).
* `/proc` and cgroup readings exist only on Linux (Render). On Windows the resource lines are simply absent.
* Diagnostics cannot predict or heal failures; they surface evidence and recommend where to look.
* The concurrency guard covers the time a view takes to *build* its response (the XLSX workbook); a streamed CSV body is not counted.

## Suggested production setup (all optional)
```
# Render environment (nothing here is required)
OPS_AUTO_ANALYZE=1                 # periodic analysis
OPS_AUTO_MITIGATION=0              # leave off until you trust the findings
DB_STATEMENT_TIMEOUT_MS=30000      # after checking your slowest legitimate query
DB_LOCK_TIMEOUT_MS=5000
DB_IDLE_IN_TRANSACTION_TIMEOUT_MS=60000
# AI advice, only if you want it (costs per call; budget 24/day by default):
OPS_AI_ENABLED=1  OPS_AI_MODEL=<model id from your provider>  OPS_AI_API_KEY=<secret>
```
Cron / background worker commands: `python manage.py ops_diagnose` (every 5 min), `python manage.py reap_stalled_jobs`
(every 15 min), `python manage.py run_jobs --loop` (only with `CRM_JOBS_MODE=worker`), plus the existing
`process_lead_sync`, `auto_end_attendance`, `monitor_staff_activity`, `purge_soft_deleted_contacts`.
A Render *background worker* is a separate paid service; a Render cron job is billed by run time - check current pricing before enabling.
