# Autonomous operations — architecture, action policy, failure modes, budgets

This document is deliberately specific about what **exists**, what is **partial** and what is **not built** (and why).
Nothing in it was load-tested: the authoring environment could not run Django. See the test status in the implementation report.

## 1. Architecture

```mermaid
flowchart LR
  R[HTTP request] --> M[OpsMiddleware]
  M -->|HEAVY GET + defer flag on| D[503 Retry-After<br/>1 in N admitted]
  M --> V[Django view / DB]
  M -->|counts, ms, route, sampled SQL shapes| C[(in-memory ring buffers<br/>Collector + QueryStats)]
  S[snapshot: /proc, cgroup, pg views,<br/>job & sync backlog, cache stats] --> A
  C --> A[Analyzer: deterministic rules]
  A --> F[Findings] --> E[(Audit Log events<br/>cooldown + hourly cap)]
  F -->|confirmations >= N, preconditions met| X[Action registry<br/>2 allow-listed actions]
  X --> FL[(cache flags, self-expiring)] --> M
  X --> EV[evaluate after T: improved / neutral / worse]
  EV -->|worse| RB[rollback + escalation banner]
  EV --> P[Policy v+1 (bounded, one step, cooldown)]
  P --> X
  F -.->|optional, advisory text only| AI[AI adapter]
  AI -.-> E
```
Triggers: opportunistic after requests (`OPS_AUTO_ANALYZE`, off by default), the `/ops/` page, `manage.py ops_diagnose`.

## 2. Requirement coverage (your autonomous-management brief)

| # | Requirement | State | What exists / what is missing |
|---|---|---|---|
| 1 | Observability | **Partial** | Per-route latency p50/p95, 5xx rate, queries/request, DB time share (per worker, bounded buffer); CPU load, memory (cgroup-aware), disk, network bytes (Linux only); PostgreSQL connections vs max, lock waits, longest transaction (fixed read-only statements); job/import/sync backlog; cache hits/misses per namespace; sampled SQL shapes. **Missing:** in-flight concurrency gauge, cache evictions/latency (needs a cache backend that exposes them), job execution-time/retry stats, long-term retention (only in-memory buffers + capped Audit Log events). |
| 2 | Request scheduling | **Partial** | Workload classes (critical / interactive / heavy / background), deterministic admission control: only GET/HEAD to HEAVY routes can be deferred, fair share 1-in-N, time-boxed, never counted as errors; export concurrency cap; login/pairing rate limits. **Missing:** deferring *background jobs* under load, per-class queues/priorities (the app has no request queue to reorder - gunicorn owns that), adaptive rate limits. Critical writes are never delayed by design. |
| 3 | Adaptive database management | **Partial** | N+1 / hot-shape detection (sampled), PostgreSQL pressure findings, opt-in statement/lock/idle timeouts. **Missing:** index evaluation from query plans (needs a human with EXPLAIN access), any automatic DB change. Intentional: no AI-generated SQL, no schema change, ever. |
| 4 | Autonomous caching | **Partial** | Versioned keys, invalidation, single-flight stampede protection (per process), TTL multiplier adjusted by the bounded policy, hit-rate telemetry and a "cache ineffective" finding, safe fallback when the cache is down. **Missing:** *discovering* new cache candidates automatically (no code path), bounded cache memory (depends on the cache backend - LocMem default has a small entry cap; set `CACHES` `MAX_ENTRIES`), cross-worker consistency (needs a shared cache). |
| 5 | Self-learning | **Implemented as feedback control, not ML** | Versioned bounded policy (`ops_policy_change`), predicted vs observed recorded, one-step changes, cooldown, rollback, no customer data. **Missing:** offline/staging evaluation of risky changes (there is no staging in this repo), any trained model. |
| 6 | Code-change discovery | **Partial** | `manage.py ops_inventory` (+ `--check` for CI): routes with class, models, commands, cache namespaces, dependencies, drift vs `crm/ops/baseline.json`; a test fails when a route has no workload class. **Missing:** git/deploy integration, automatic pre/post latency comparison (needs CI + a staging DB), automatic baseline refresh. It never patches code, migrates or deploys. |
| 7 | Controlled actions | **Implemented (2 actions)** | Registry with trigger, confirmations, scope, duration, cooldown, daily cap, success criterion, rollback, escalation; high-impact operations have no code path. |
| 8 | Validation | **Partly done** | Tests written (not run). Executed: a pure-Python micro-benchmark (`fingerprint()` ≈ 9 µs per query, CPython 3.12, this sandbox). **Not done:** load tests, concurrency tests against PostgreSQL, request-level overhead measurement - need your machine (see report). |

## 3. Workload classes
| Class | Routes (today) | Can be deferred? |
|---|---|---|
| critical | login/logout/register/password reset, `healthz`, lead & contact create/edit/action/delete, bulk_action, import start/undo, `api_lead_create`, calling pair/sync, activity & attendance & lunch endpoints | **Never** (any method) |
| heavy | exports, import error CSV, reports (page, export and the `bi_data` JSON feed), performance, document analytics, calling dashboard, audit log, attendance admin list/events | Only GET/HEAD, only while "defer heavy requests" is active, 1 in N always admitted |
| background | import progress, job status, activity status polling | No (cheap) |
| interactive | everything else (61 routes) and every unknown/new route | No |

## 4. Action-policy matrix
| Action | Trigger (precondition) | Confidence | Scope | Max duration | Cooldown / cap | Success criterion | Rollback | Escalation | Approval |
|---|---|---|---|---|---|---|---|---|---|
| `extend_report_cache` | `latency_high` (≥ warning) **and** the slowest route is a cached report | ≥ `OPS_CONFIRMATIONS` (2) consecutive runs | Namespaces `analytics_perf`, `analytics_docs`, `bi_reports`; TTL × policy multiplier (1–10) | `OPS_MITIGATION_SECONDS` (10 min) | 30 min / 3 per day | p95 ≤ 90 % of before = improved; ≥ 120 % or 5xx +2 pts = worse | auto-expiry, admin button, early on recovery or on "worse" | `ops_escalation` entry + banner on `/ops/` | none (low risk) |
| `defer_heavy_requests` | `latency_high`/`memory_low`/`db_latency_high` **critical**, or `db_connections_high` | same | HEAVY GET/HEAD only | `OPS_SHED_SECONDS` (5 min) | 30 min / shared daily cap | same | same | same | none (low risk) |
| Anything in `NOT_AUTOMATABLE` (schema/migration, source change, data deletion, secrets/env, deployment, spend, arbitrary SQL, shell) | — | — | **no code path exists** | — | — | — | — | — | **always a human** |

Everything automatic is **off** unless `OPS_AUTO_MITIGATION=1`. Manual application from `/ops/` needs an admin and is audited.

## 5. Learning method (what "adaptive" means here)
A bounded hill-climbing **feedback controller**: after an automatic action it compares p95/error rate before and after,
labels the outcome, and moves one policy parameter by one step (≤ 1 per `OPS_POLICY_COOLDOWN_SECONDS`), within hard
min/max. It adapts to *this* server's measured behaviour but is not machine learning and does not "predict" failures. The
AI adapter writes advisory text only and cannot influence any parameter.

## 6. Failure modes
| Failure | Behaviour |
|---|---|
| Cache down | Reports computed directly; throttles fail open; flags unavailable → no mitigation applied; CRM works. |
| AI provider down / slow / over budget | 10 s timeout, daily budget, deterministic findings still shown; nothing else changes. |
| Diagnostics code raises | Caught (`run_diagnostics` never raises); middleware recording errors are swallowed; request unaffected. |
| Database down | `db_unreachable` finding (if the audit write also fails it is only logged); admission control and metrics need no DB. |
| Process restart | In-memory metrics and cache flags are lost (mitigations simply stop = safe state); policy and events survive in the Audit Log. |
| Several workers | Metrics/flags are per worker with the default cache (approximate); budgets and cooldowns are database-backed (exact). |
| False positive finding | Worst case a report is a few minutes stale or a heavy download is asked to retry; auto-expires; evaluated and rolled back if harmful. |
| Oscillation | Confirmations, cooldowns, one-step changes, bounded parameters, flags that expire; "worse" backs the policy off. |
| Monitoring overhead too high | `OPS_ENABLED=0` (pass-through) or `OPS_QUERY_SAMPLE_RATE=0`. |

## 7. Resource budgets (design budgets, not measurements)
| Resource | Budget |
|---|---|
| Memory per web process | Collector ≤ 2,000 samples (~0.3 MB); SQL-shape table ≤ 200 entries + 100 N+1 records (~0.1 MB); counters/locks negligible |
| CPU per request | 2 timer calls + 1 wrapper + 1 append; SQL fingerprinting only for `OPS_QUERY_SAMPLE_RATE` (10 %) of requests at ≈ 9 µs per query (measured micro-benchmark) |
| Database | A diagnostics run ≈ 10 tiny read queries (backlog counts, 4 `pg_*` reads, event checks) at most once per `OPS_ANALYZE_INTERVAL_SECONDS`; ≤ 12 diagnostic audit rows per hour plus action/policy/AI rows |
| Network | AI call ≤ ~8 KB request, ≤ 24 calls/day; nothing else leaves the server |
| Money | No paid service is started by this code; optional worker/cron and AI calls cost whatever your provider charges |

## 8. What needs extra infrastructure (not built)
Shared cache (Redis or DB cache) for exact cross-worker throttling/flags/metrics · a staging environment + CI for pre/post-release
performance comparison and offline policy evaluation · metrics storage (Prometheus/Grafana or hosted APM) for long-term trends ·
a PostgreSQL role with `pg_stat_statements` for real query-plan/index analysis · a background worker/cron for `run_jobs`, `ops_diagnose`.

## 9. Update: reliability manager (shared coordination, hysteresis, breaker, deferred exports, ramp)
See `docs/RELIABILITY_MANAGER.md`. Changes to the matrix above: mitigation flags, cooldowns, confirmations, evaluation records, hysteresis memory, the
kill switch, circuit-breaker state, probe claims, retry budget, the analysis lock and the worker heartbeat now live in the shared database store
(`crm/ops/shared.py`) instead of per-process memory, so multiple Render instances agree. Requirement 2 ("defer exports/reports to a bounded queue") is now
met for lead/contact exports (durable queue, permission re-check, bounded, retained 24 h); admin report *pages* cannot be queued meaningfully and are still
answered with a 503 + Retry-After for the fair-share remainder. "Predictive trend analysis" is NOT implemented: no validated forecast exists, so none is claimed.
Still not built: deferral of arbitrary background job kinds, cache eviction/latency telemetry, Render API integration (needs credentials), staging evaluation.
