"""
Deterministic rules over a metrics snapshot. Pure functions: no database, no cache, no network, so every rule is
unit-testable. A Finding says what is wrong, shows the evidence, recommends what to look at and - only where a
safe, allow-listed mitigation exists - names it (``action``). Nothing here acts on anything.
"""
from dataclasses import dataclass, field

from . import config, hysteresis, sync_health

INFO, WARN, CRITICAL = "info", "warning", "critical"
SEVERITY_ORDER = {INFO: 0, WARN: 1, CRITICAL: 2}

# Routes whose cost is dominated by cached admin report queries: lengthening the report cache TTL can help them.
REPORT_ROUTES = {"performance", "document_analytics", "reports", "bi_data", "dashboard", "calling_dashboard"}


@dataclass
class Finding:
    code: str
    severity: str
    title: str
    recommendation: str
    evidence: dict = field(default_factory=dict)
    action: str = ""            # name of an allow-listed mitigation (see actions.ALLOWED), or ""

    def as_dict(self):
        return {"code": self.code, "severity": self.severity, "title": self.title,
                "recommendation": self.recommendation, "evidence": self.evidence, "action": self.action}


def _level(value, warn, crit):
    if value is None:
        return None
    if value >= crit:
        return CRITICAL
    if value >= warn:
        return WARN
    return None


def _level_low(value, warn, crit):
    """Like _level, for "too LOW is bad" values (free memory / disk)."""
    if value is None:
        return None
    if value <= crit:
        return CRITICAL
    if value <= warn:
        return WARN
    return None


def _hyst(snap, key, value, warn, crit, low=False):
    """Severity of a signal WITH hysteresis. The previous level comes from shared state (snap["prev_levels"], loaded
    by the service) and the new one is reported back in snap["levels_out"]; without history the plain thresholds apply."""
    prev = (snap.get("prev_levels") or {}).get(key)
    level = hysteresis.next_level(prev, value, warn, crit, float(config.get("OPS_RECOVERY_RATIO")), low)
    snap.setdefault("levels_out", {})[key] = level
    return None if level == "ok" else level


def analyze(snap):
    c = config.get
    findings = []
    req, res = snap.get("requests", {}), snap.get("resources", {})
    db, bl = snap.get("db", {}), snap.get("backlog", {})
    enough = req.get("count", 0) >= c("OPS_MIN_SAMPLES")
    top = [r["route"] for r in req.get("routes", [])[:3]]

    if enough:
        sev = _hyst(snap, "p95_ms", req.get("p95_ms"), c("OPS_P95_WARN_MS"), c("OPS_P95_CRIT_MS"))
        if sev:
            slow_reports = bool(top) and top[0] in REPORT_ROUTES
            findings.append(Finding(
                "latency_high", sev, f"95th-percentile response time is {req['p95_ms']:.0f} ms",
                "Open the slowest routes below and check their query counts and filters; paginate or cache what is "
                "expensive." + (" The slowest route is a cached admin report, so a longer report-cache TTL may help."
                                if slow_reports else ""),
                {"p95_ms": req["p95_ms"], "p50_ms": req.get("p50_ms"), "requests": req["count"], "slowest_routes": top},
                action="extend_report_cache" if slow_reports else ""))
        sev = _hyst(snap, "error_rate", req.get("error_rate"), c("OPS_ERROR_RATE_WARN"), c("OPS_ERROR_RATE_CRIT"))
        if sev:
            bad = [r["route"] for r in req.get("routes", []) if r["errors"]][:3]
            findings.append(Finding(
                "error_rate_high", sev, f"{req['error_rate'] * 100:.1f}% of requests ended in a server error",
                "Look at the application log around the time of the errors (each response carries an X-Request-ID "
                "that is also in the log line) and at the routes listed.",
                {"error_rate": req["error_rate"], "requests": req["count"], "routes_with_errors": bad}))
        heavy = [r for r in req.get("routes", []) if r["count"] >= 5 and r["avg_queries"] >= c("OPS_QUERIES_PER_REQUEST_WARN")]
        if heavy:
            findings.append(Finding(
                "query_count_high", WARN, "Some routes run many SQL queries per request (possible N+1)",
                "Check these routes for per-row queries; use select_related/prefetch_related or one batched query.",
                {"routes": [{"route": r["route"], "avg_queries": r["avg_queries"], "requests": r["count"]} for r in heavy[:5]]}))
        if req.get("db_share", 0) >= c("OPS_DB_TIME_SHARE_WARN") and (req.get("p95_ms") or 0) >= c("OPS_P95_WARN_MS") / 2:
            findings.append(Finding(
                "db_bound", WARN, f"{req['db_share'] * 100:.0f}% of request time is spent waiting for the database",
                "Look at slow or missing-index queries (EXPLAIN ANALYZE on the slowest routes) and at connection "
                "limits on the database plan before adding application workers.",
                {"db_share": req["db_share"], "p95_ms": req.get("p95_ms")}))

    mem = res.get("mem_available_pct")
    sev = _hyst(snap, "mem_available_pct", mem, c("OPS_MEM_AVAILABLE_WARN_PCT"), c("OPS_MEM_AVAILABLE_CRIT_PCT"), low=True)
    if sev:
        findings.append(Finding(
            "memory_low", sev, f"Only {mem:.0f}% of memory is available",
            "Check for large exports/imports running now (xlsx exports are built in memory), reduce gunicorn workers "
            "or threads, or move to a larger plan.", {"mem_available_pct": mem, "process_rss_mb": res.get("process_rss_mb")}))
    disk = res.get("disk_free_pct")
    sev = _hyst(snap, "disk_free_pct", disk, c("OPS_DISK_FREE_WARN_PCT"), c("OPS_DISK_FREE_CRIT_PCT"), low=True)
    if sev:
        findings.append(Finding(
            "disk_low", sev, f"Only {disk:.0f}% of disk space is free",
            "Remove old import files under import_uploads/ and old logs, or grow the disk.", {"disk_free_pct": disk}))
    load = res.get("load_per_cpu")
    if load is not None and load >= c("OPS_LOAD_PER_CPU_WARN"):
        findings.append(Finding(
            "cpu_load_high", WARN, f"CPU load is {load:.1f}x the number of cores",
            "Look for heavy background work (imports, bulk jobs, exports) and reduce concurrency or scale up.",
            {"load_per_cpu": load}))

    if db and not db.get("ok", True):
        findings.append(Finding(
            "db_unreachable", CRITICAL, "The database did not answer a trivial query",
            "Check the database service status, connection limits and credentials on the hosting dashboard.",
            {"error": db.get("error", "")}))
    else:
        sev = _hyst(snap, "db_latency_ms", db.get("latency_ms") if db else None, c("OPS_DB_LATENCY_WARN_MS"), c("OPS_DB_LATENCY_CRIT_MS"))
        if sev:
            findings.append(Finding(
                "db_latency_high", sev, f"A trivial database query took {db['latency_ms']:.0f} ms",
                "The database (or the network to it) is slow: check its load, connection count and region.",
                {"latency_ms": db["latency_ms"]}))

    if bl.get("jobs_stalled"):
        findings.append(Finding(
            "jobs_stalled", WARN, f"{bl['jobs_stalled']} background job(s) have shown no progress",
            "The server was probably restarted while they ran. Run `python manage.py reap_stalled_jobs` (or open the "
            "job page) to mark them failed, then re-run only what is left.", {"jobs_stalled": bl["jobs_stalled"]}))
    if bl.get("jobs_queued", 0) >= c("OPS_JOB_BACKLOG_WARN"):
        findings.append(Finding(
            "jobs_backlog", WARN, f"{bl['jobs_queued']} background jobs are waiting",
            "If CRM_JOBS_MODE=worker, make sure `python manage.py run_jobs --loop` is running.",
            {"jobs_queued": bl["jobs_queued"]}))
    if bl.get("imports_stalled"):
        findings.append(Finding(
            "imports_stalled", WARN, f"{bl['imports_stalled']} import(s) stopped responding",
            "Open Import Data: use Resume (or Reset & re-validate for a batch that had not imported anything yet).",
            {"imports_stalled": bl["imports_stalled"]}))
    if bl.get("sync_pending", 0) >= c("OPS_SYNC_BACKLOG_WARN"):
        findings.append(Finding(
            "sync_backlog", WARN, f"{bl['sync_pending']} lead sync events are pending",
            "Check that the lead-sync drain (`process_lead_sync`) is running and that n8n / Google Sheets are reachable.",
            {"sync_pending": bl["sync_pending"], "sync_failed": bl.get("sync_failed", 0)}))

    if bl.get("wa_failed", 0) >= c("OPS_WA_FAILED_WARN"):
        findings.append(Finding(
            "whatsapp_forward_failed", WARN, f"{bl['wa_failed']} WhatsApp forward deliveries failed or are unconfirmed",
            "Messages are stored durably. Open Engage > WhatsApp Cloud API: check the receiver (n8n) is reachable, then retry the failed deliveries.",
            {"wa_failed": bl["wa_failed"], "wa_pending": bl.get("wa_pending", 0)}))
    wage_q = bl.get("wa_oldest_age_s")
    if wage_q is not None:
        sev = _hyst(snap, "wa_oldest_age_s", wage_q, c("OPS_QUEUE_AGE_WARN_SECONDS"), c("OPS_QUEUE_AGE_CRIT_SECONDS"))
        if sev:
            findings.append(Finding(
                "whatsapp_forward_delayed", sev, f"The oldest due WhatsApp forward has waited {wage_q / 60:.0f} min",
                "Nothing is lost (durable outbox). Check the forwarding receiver and the delivery command (`deliver_whatsapp_forwards`).",
                {"oldest_age_s": round(wage_q), "pending": bl.get("wa_pending", 0)}))

    nplus1 = (snap.get("queries") or {}).get("nplus1") or []
    if nplus1:
        findings.append(Finding(
            "n_plus_one_detected", WARN, f"The same SQL shape ran {nplus1[0]['repeats']}+ times inside one request ({nplus1[0]['route']})",
            "Replace the per-row lookup with select_related/prefetch_related or one batched query (shape below).",
            {"suspects": nplus1[:3]}))
    for ns, st in sorted((snap.get("cache") or {}).items()):
        lookups = st.get("hits", 0) + st.get("misses", 0)
        if lookups >= c("OPS_CACHE_MIN_LOOKUPS") and st.get("hit_rate", 1.0) < c("OPS_CACHE_HIT_WARN"):
            findings.append(Finding(
                "cache_ineffective", INFO, f"Cache '{ns}' hit rate is only {st['hit_rate'] * 100:.0f}% over {lookups} lookups",
                "Its keys may be too specific or its TTL too short for the traffic; compare latency with and without it before widening it.",
                {"namespace": ns, "hit_rate": st["hit_rate"], "lookups": lookups}))
    pg = snap.get("pg") or {}
    if pg.get("max_connections") and pg.get("connections", 0) * 100.0 / pg["max_connections"] >= c("OPS_DB_CONN_WARN_PCT"):
        findings.append(Finding(
            "db_connections_high", WARN, f"{pg['connections']} of {pg['max_connections']} database connections are in use",
            "Lower gunicorn workers/threads or CONN_MAX_AGE, or add a pooler; do not raise worker counts first.",
            {"connections": pg["connections"], "max_connections": pg["max_connections"]}))
    if pg.get("lock_waits", 0) >= 1:
        findings.append(Finding(
            "db_lock_waits", WARN, f"{pg['lock_waits']} lock request(s) are waiting",
            "Find the long-running transaction holding the lock (pg_stat_activity) - often a bulk job or an import chunk.",
            {"lock_waits": pg["lock_waits"], "longest_txn_s": pg.get("longest_txn_s")}))
    if pg.get("longest_txn_s", 0) >= 60:
        findings.append(Finding(
            "long_transaction", WARN, f"A transaction has been open for {pg['longest_txn_s']:.0f} s",
            "Check bulk delete/imports; keep transactions short and never hold one open during an external call.",
            {"longest_txn_s": pg["longest_txn_s"]}))

    age = bl.get("jobs_oldest_age_s")
    if age is not None:
        sev = _hyst(snap, "jobs_oldest_age_s", age, c("OPS_QUEUE_AGE_WARN_SECONDS"), c("OPS_QUEUE_AGE_CRIT_SECONDS"))
        if sev:
            findings.append(Finding(
                "queue_stalled", sev, f"The oldest queued background job has waited {age / 60:.0f} min",
                "Check the job worker (`run_jobs --loop`) when CRM_JOBS_MODE=worker, or restart-recover with `reap_stalled_jobs`.",
                {"oldest_age_s": round(age), "queued": bl.get("jobs_queued", 0)}))
    sage = bl.get("sync_oldest_age_s")
    kind = sync_health.classify(bl, warn_age_s=c("OPS_QUEUE_AGE_WARN_SECONDS"), stale_after=c("OPS_WORKER_STALE_SECONDS"))
    if kind == "workflow_disabled":
        code, title, rec = sync_health.describe(kind, bl)
        findings.append(Finding(code, WARN, title, rec, {"pending": bl.get("sync_pending", 0)}))
    elif sage is not None:
        # Severity still comes from the age with hysteresis, but the TEXT now names the actual cause (worker stopped /
        # n8n unreachable / retrying / just slow) instead of always pointing at both worker and n8n.
        sev = _hyst(snap, "sync_oldest_age_s", sage, c("OPS_QUEUE_AGE_WARN_SECONDS"), c("OPS_QUEUE_AGE_CRIT_SECONDS"))
        if sev and kind != "ok":
            code, title, rec = sync_health.describe(kind, bl)
            findings.append(Finding(code, sev, title, rec, {
                "oldest_age_s": round(sage), "pending": bl.get("sync_pending", 0), "retrying": bl.get("sync_retrying", 0),
                "worker_age_s": None if bl.get("sync_worker_age_s") is None else round(min(bl["sync_worker_age_s"], 10 ** 6)),
                "n8n_failing": bool(bl.get("sync_n8n_failing"))}))
        elif sev:   # age is high (hysteresis keeps a recovering warning up) but nothing is classified as wrong now
            code, title, rec = sync_health.describe("delayed", bl)
            findings.append(Finding(code, sev, title, rec, {"oldest_age_s": round(sage), "pending": bl.get("sync_pending", 0)}))
    if bl.get("sync_failed_recent", 0):
        findings.append(Finding(
            "sync_permanent_failures", WARN, f"{bl['sync_failed_recent']} lead sync event(s) gave up in the last 7 days",
            "These leads are saved in the CRM but did not reach Google Sheets. Fix the cause (see the last error in "
            "`process_lead_sync --status`), then run `process_lead_sync --requeue-failed`.",
            {"failed_recent": bl["sync_failed_recent"], "failed_total": bl.get("sync_failed", 0)}))
    if bl.get("deferred_queued", 0) >= 0.8 * c("OPS_DEFERRED_MAX_QUEUE"):
        findings.append(Finding(
            "deferred_queue_full", WARN, f"{bl['deferred_queued']} deferred exports are queued (limit {c('OPS_DEFERRED_MAX_QUEUE')})",
            "New exports are refused with a retry message once the limit is reached; find out what keeps the system under pressure.",
            {"deferred_queued": bl["deferred_queued"]}))
    wage = bl.get("worker_age_s")
    if wage is not None and wage >= c("OPS_WORKER_STALE_SECONDS") and bl.get("jobs_queued", 0) > 0:
        findings.append(Finding(
            "worker_down", CRITICAL, f"The job worker has not reported for {wage / 60:.0f} min while jobs are queued",
            "Restart the Render background worker running `python manage.py run_jobs --loop`.",
            {"worker_age_s": round(wage), "queued": bl.get("jobs_queued", 0)}))
    for name, st in sorted((snap.get("integrations") or {}).items()):
        if st.get("state") == "open":
            long_open = st.get("open_for_s", 0) >= 900
            findings.append(Finding(
                "integration_circuit_open", CRITICAL if long_open else WARN,
                f"The {name} integration is paused (circuit open, {st.get('open_for_s', 0) / 60:.0f} min)",
                "Nothing is lost: events stay in the durable queue and are retried with backoff. Check that the service is reachable; "
                "a probe request is sent automatically and the circuit closes on the first success.",
                {"integration": name, "failures_total": st.get("open_count", 0), "retry_in_s": st.get("retry_in_s", 0)}))
        elif (st.get("p95_s") or 0) >= c("OPS_EXTERNAL_LATENCY_WARN_SECONDS"):
            findings.append(Finding(
                "integration_slow", WARN, f"The {name} integration is slow (p95 {st['p95_s']:.1f} s)",
                "Slow external calls hold web workers; keep delivery in the queue and check the provider.",
                {"integration": name, "p95_s": st["p95_s"]}))
    if snap.get("kill_switch"):
        findings.append(Finding("kill_switch_on", INFO, "Autonomous operations are switched off (kill switch)",
                                "No automatic mitigation, admission control, circuit breaking or retry budgeting is active; "
                                "measurement continues. Switch it on again from this page or `manage.py ops_kill_switch off`."))

    findings.sort(key=lambda f: SEVERITY_ORDER[f.severity], reverse=True)
    return findings
