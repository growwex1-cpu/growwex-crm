"""Thresholds and switches. Every value can be overridden in Django settings (see kota_money/settings.py, "OPERATIONS" block)."""
from django.conf import settings

DEFAULTS = {
    # switches
    "OPS_ENABLED": True,                    # cheap per-request timing + request ids
    "OPS_AUTO_ANALYZE": False,              # background analysis every OPS_ANALYZE_INTERVAL_SECONDS (opt-in)
    "OPS_AUTO_MITIGATION": False,           # allow-listed automatic mitigation (opt-in)
    "OPS_AI_ENABLED": False,                # advisory AI summary (opt-in; also needs OPS_AI_MODEL + OPS_AI_API_KEY)
    # collection
    "OPS_SLOW_REQUEST_MS": 2000,
    "OPS_WINDOW_SECONDS": 300,
    "OPS_MAX_SAMPLES": 2000,
    "OPS_MIN_SAMPLES": 20,
    "OPS_ANALYZE_INTERVAL_SECONDS": 300,
    # thresholds
    "OPS_P95_WARN_MS": 1500,
    "OPS_P95_CRIT_MS": 4000,
    "OPS_ERROR_RATE_WARN": 0.02,
    "OPS_ERROR_RATE_CRIT": 0.10,
    "OPS_QUERIES_PER_REQUEST_WARN": 40,
    "OPS_DB_TIME_SHARE_WARN": 0.70,
    "OPS_MEM_AVAILABLE_WARN_PCT": 15,
    "OPS_MEM_AVAILABLE_CRIT_PCT": 7,
    "OPS_DISK_FREE_WARN_PCT": 15,
    "OPS_DISK_FREE_CRIT_PCT": 5,
    "OPS_LOAD_PER_CPU_WARN": 1.5,
    "OPS_DB_LATENCY_WARN_MS": 250,
    "OPS_DB_LATENCY_CRIT_MS": 1000,
    "OPS_JOB_BACKLOG_WARN": 20,
    "OPS_SYNC_BACKLOG_WARN": 200,
    "OPS_WA_FAILED_WARN": 5,                # WhatsApp->n8n forward deliveries failed/unconfirmed before a finding is raised (monitoring only)
    # event / mitigation budgets
    "OPS_COOLDOWN_SECONDS": 1800,           # same finding is recorded at most once per cooldown
    "OPS_EVENTS_PER_HOUR_MAX": 12,
    "OPS_MITIGATION_SECONDS": 600,          # a mitigation always expires by itself (the rollback)
    "OPS_MITIGATION_COOLDOWN_SECONDS": 1800,
    "OPS_MITIGATION_MAX_PER_DAY": 3,
    "OPS_TTL_MULTIPLIER": 5,
    "OPS_TTL_MULTIPLIER_MAX": 10,           # hard upper bound the controller can never exceed
    "OPS_SHED_ADMIT_EVERY": 4,              # while deferring heavy GETs, admit 1 in N (fair share, no starvation)
    "OPS_SHED_SECONDS": 300,
    "OPS_CONFIRMATIONS": 2,                 # consecutive diagnostic runs that must agree before an AUTOMATIC action
    "OPS_EVAL_AFTER_SECONDS": 120,          # wait before judging an action's effect
    "OPS_EVAL_IMPROVE_RATIO": 0.9,          # p95 <= 90% of before  -> improved
    "OPS_EVAL_WORSE_RATIO": 1.2,            # p95 >= 120% of before -> worse (action is rolled back)
    "OPS_POLICY_COOLDOWN_SECONDS": 1800,    # at most one automatic policy step per cooldown
    "OPS_QUERY_SAMPLE_RATE": 0.1,           # share of requests whose SQL shapes are fingerprinted
    "OPS_NPLUS1_REPEATS": 15,               # same SQL shape this many times in ONE request = N+1 suspect
    "OPS_QUERY_STATS_MAX": 200,             # bounded number of tracked SQL shapes
    "OPS_CACHE_HIT_WARN": 0.2,              # report-cache hit rate below this (with enough lookups) is flagged
    "OPS_CACHE_MIN_LOOKUPS": 100,
    "OPS_DB_CONN_WARN_PCT": 80,
    # reliability manager
    "OPS_ADMISSION_CONTROL": True,          # per-request deferral/ramp of HEAVY GETs (reads shared state, memoised)
    "OPS_KILL_SWITCH": False,               # env/deploy-level kill switch (a shared, admin-set one also exists)
    "OPS_SHARED_CACHE_SECONDS": 5,          # how long an instance may reuse a shared-state read (0 = always read the DB)
    "OPS_RECOVERY_RATIO": 0.8,              # recovery threshold = warn/crit threshold x ratio (hysteresis)
    "OPS_RECOVERY_STEPS": 4,                # gradual recovery: admission ramps up in this many stages ...
    "OPS_RECOVERY_STEP_SECONDS": 60,        # ... each lasting this long
    "OPS_CIRCUIT_BREAKER_ENABLED": True,
    "OPS_CB_FAILURE_THRESHOLD": 5,          # consecutive infrastructure failures that open a breaker
    "OPS_CB_OPEN_SECONDS": 30,              # first open period; doubles on every failed probe ...
    "OPS_CB_OPEN_MAX_SECONDS": 600,         # ... up to this cap
    "OPS_CB_PROBE_SECONDS": 30,             # only one half-open probe per this many seconds (across instances)
    "OPS_RETRY_BUDGET_ENABLED": True,
    "OPS_RETRY_BUDGET_PER_MINUTE": 30,      # retries (not first attempts) per integration per minute, across instances
    "OPS_RETRY_JITTER": 0.2,                # +/- fraction applied to every retry delay
    "OPS_DEFERRED_EXPORTS": True,           # queue exports instead of 503 while the defer mitigation is active
    "OPS_DEFERRED_MAX_QUEUE": 20,           # queued + running deferred exports, all users
    "OPS_DEFERRED_PER_USER": 2,
    "OPS_DEFERRED_MAX_BYTES": 8 * 1024 * 1024,   # compressed size cap of one stored export
    "OPS_DEFERRED_RETENTION_HOURS": 24,
    "OPS_DEFERRED_MAX_ATTEMPTS": 2,         # automatic retries of an interrupted export (read-only, so safe)
    "OPS_DEFERRED_STALL_SECONDS": 600,
    "OPS_QUEUE_AGE_WARN_SECONDS": 600,
    "OPS_QUEUE_AGE_CRIT_SECONDS": 1800,
    "OPS_WORKER_STALE_SECONDS": 180,
    "OPS_EXTERNAL_LATENCY_WARN_SECONDS": 5.0,
    # AI adapter budgets
    "OPS_AI_TIMEOUT_SECONDS": 10,
    "OPS_AI_MAX_CALLS_PER_DAY": 24,
    # protection
    "OPS_MAX_CONCURRENT_EXPORTS": 3,        # 0 = unlimited
}


def get(name):
    return getattr(settings, name, DEFAULTS[name])


def snapshot():
    """The effective configuration (no secrets) for the dashboard."""
    return {k: get(k) for k in DEFAULTS}
