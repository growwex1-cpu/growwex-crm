"""
In-process request metrics + resource readings. Memory use is bounded (a fixed-size deque) and recording is a
single lock-protected append. Metrics are PER WORKER PROCESS: with several gunicorn workers each one sees its own
traffic (the dashboard says so). Resource readings come from /proc and cgroups when present (Linux/Render) and are
simply omitted elsewhere (e.g. Windows) - never an error.
"""
import collections
import datetime
import math
import os
import shutil
import threading
import time

from django.conf import settings

from django.utils import timezone

from . import config, shared


def percentile(values, pct):
    """Nearest-rank percentile of a list of numbers (None for an empty list)."""
    if not values:
        return None
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[k]


class Collector:
    def __init__(self, maxlen=None):
        self._lock = threading.Lock()
        self._samples = collections.deque(maxlen=maxlen or int(config.get("OPS_MAX_SAMPLES")))

    def record(self, route, method, status, duration_ms, queries, db_ms, now=None):
        with self._lock:
            self._samples.append((now if now is not None else time.time(), route or "unmatched", method, int(status),
                                  float(duration_ms), int(queries), float(db_ms)))

    def window(self, seconds, now=None):
        cutoff = (now if now is not None else time.time()) - seconds
        with self._lock:
            return [s for s in self._samples if s[0] >= cutoff]

    def clear(self):
        with self._lock:
            self._samples.clear()

    def summary(self, seconds=None, now=None):
        seconds = seconds or int(config.get("OPS_WINDOW_SECONDS"))
        rows = self.window(seconds, now)
        n = len(rows)
        out = {"window_seconds": seconds, "count": n, "error_rate": 0.0, "p50_ms": None, "p95_ms": None,
               "max_ms": None, "avg_queries": 0.0, "db_share": 0.0, "routes": []}
        if not n:
            return out
        durations = [r[4] for r in rows]
        total_ms = sum(durations) or 1.0
        out.update({
            "error_rate": round(sum(1 for r in rows if r[3] >= 500) / n, 4),
            "p50_ms": round(percentile(durations, 50), 1), "p95_ms": round(percentile(durations, 95), 1),
            "max_ms": round(max(durations), 1), "avg_queries": round(sum(r[5] for r in rows) / n, 1),
            "db_share": round(min(1.0, sum(r[6] for r in rows) / total_ms), 3),
        })
        by_route = collections.defaultdict(list)
        for r in rows:
            by_route[r[1]].append(r)
        routes = []
        for name, items in by_route.items():
            d = [i[4] for i in items]
            routes.append({"route": name, "count": len(items), "p95_ms": round(percentile(d, 95), 1),
                           "avg_queries": round(sum(i[5] for i in items) / len(items), 1),
                           "errors": sum(1 for i in items if i[3] >= 500)})
        routes.sort(key=lambda r: (r["p95_ms"], r["count"]), reverse=True)
        out["routes"] = routes[:8]
        return out


collector = Collector()


class QueryStats:
    """Bounded table of SQL shapes: count, total and worst time per shape, plus recent N+1 suspects. Holds only
    normalised SQL text (see fingerprint.py) and numbers; the least expensive shape is evicted when full."""

    def __init__(self, maxlen=None):
        self._lock = threading.Lock()
        self._max = maxlen or int(config.get("OPS_QUERY_STATS_MAX"))
        self._shapes = {}
        self._nplus1 = collections.deque(maxlen=100)

    def observe(self, fp_id, text, count, total_ms, route):
        with self._lock:
            e = self._shapes.get(fp_id)
            if e is None:
                if len(self._shapes) >= self._max:
                    self._shapes.pop(min(self._shapes, key=lambda k: self._shapes[k]["total_ms"]))
                e = self._shapes[fp_id] = {"shape": text, "count": 0, "total_ms": 0.0, "worst_route": route, "worst_ms": 0.0}
            e["count"] += count
            e["total_ms"] += total_ms
            if total_ms > e["worst_ms"]:
                e["worst_ms"], e["worst_route"] = total_ms, route

    def record_nplus1(self, route, fp_id, text, repeats, now=None):
        with self._lock:
            self._nplus1.append((now if now is not None else time.time(), route, fp_id, text, int(repeats)))

    def top(self, n=5):
        with self._lock:
            rows = sorted(self._shapes.items(), key=lambda kv: kv[1]["total_ms"], reverse=True)[:n]
        return [{"id": k, "shape": v["shape"][:160], "count": v["count"], "total_ms": round(v["total_ms"], 1),
                 "worst_route": v["worst_route"]} for k, v in rows]

    def nplus1(self, seconds, now=None):
        cutoff = (now if now is not None else time.time()) - seconds
        with self._lock:
            rows = [r for r in self._nplus1 if r[0] >= cutoff]
        best = {}
        for _t, route, fid, text, reps in rows:
            key = (route, fid)
            if key not in best or reps > best[key]["repeats"]:
                best[key] = {"route": route, "id": fid, "shape": text[:160], "repeats": reps}
        return sorted(best.values(), key=lambda r: r["repeats"], reverse=True)[:5]

    def clear(self):
        with self._lock:
            self._shapes.clear()
            self._nplus1.clear()


query_stats = QueryStats()


# --------------------------------------------------------------------------- resources
def _read(path):
    with open(path, "r", encoding="ascii", errors="replace") as fh:
        return fh.read()


def _memory():
    """Available-memory percentage and this process's RSS, honouring a cgroup limit when one is set."""
    out = {}
    try:
        limit_raw, used_raw = _read("/sys/fs/cgroup/memory.max").strip(), _read("/sys/fs/cgroup/memory.current").strip()
        if limit_raw != "max":
            limit, used = int(limit_raw), int(used_raw)
            if limit > 0:
                out["mem_available_pct"] = round(max(0.0, (limit - used) * 100.0 / limit), 1)
                out["mem_limit_mb"] = round(limit / 1048576)
    except (OSError, ValueError):
        pass
    if "mem_available_pct" not in out:
        try:
            info = {}
            for line in _read("/proc/meminfo").splitlines():
                key, _, rest = line.partition(":")
                info[key] = int(rest.split()[0])
            if info.get("MemTotal"):
                out["mem_available_pct"] = round(info.get("MemAvailable", 0) * 100.0 / info["MemTotal"], 1)
        except (OSError, ValueError, IndexError):
            pass
    try:
        for line in _read("/proc/self/status").splitlines():
            if line.startswith("VmRSS:"):
                out["process_rss_mb"] = round(int(line.split()[1]) / 1024, 1)
    except (OSError, ValueError, IndexError):
        pass
    return out


def _network():
    """Cumulative bytes received/sent since boot (Linux only)."""
    try:
        rx = tx = 0
        for line in _read("/proc/net/dev").splitlines()[2:]:
            name, _, rest = line.partition(":")
            if name.strip() == "lo":
                continue
            cols = rest.split()
            rx, tx = rx + int(cols[0]), tx + int(cols[8])
        return {"net_rx_mb": round(rx / 1048576), "net_tx_mb": round(tx / 1048576)}
    except (OSError, ValueError, IndexError):
        return {}


def read_resources():
    out = {}
    try:
        load1 = os.getloadavg()[0]
        out["load_per_cpu"] = round(load1 / (os.cpu_count() or 1), 2)
    except (AttributeError, OSError):
        pass
    out.update(_memory())
    out.update(_network())
    try:
        usage = shutil.disk_usage(str(settings.BASE_DIR))
        out["disk_free_pct"] = round(usage.free * 100.0 / usage.total, 1)
    except (OSError, ValueError, ZeroDivisionError):
        pass
    return out


# --------------------------------------------------------------------------- database / backlog
def db_health():
    from django.db import connection

    t0 = time.perf_counter()
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        return {"ok": True, "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
    except Exception as exc:  # noqa: BLE001 - a dead database is a finding, not a crash
        return {"ok": False, "latency_ms": None, "error": type(exc).__name__}


def pg_stats():
    """PostgreSQL pressure read from supported system views with FIXED read-only statements (nothing generated, no
    parameters). Empty on other databases; any error just yields {"error": True}."""
    from django.db import connection

    if connection.vendor != "postgresql":
        return {}
    out = {}
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")
            out["connections"] = int(cur.fetchone()[0])
            cur.execute("SHOW max_connections")
            out["max_connections"] = int(cur.fetchone()[0])
            cur.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
            out["lock_waits"] = int(cur.fetchone()[0])
            cur.execute("SELECT COALESCE(max(EXTRACT(EPOCH FROM (now() - xact_start))), 0) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND xact_start IS NOT NULL AND pid <> pg_backend_pid()")
            out["longest_txn_s"] = round(float(cur.fetchone()[0]), 1)
    except Exception:  # noqa: BLE001
        out["error"] = True
    return out


def _sync_detail(now_dt):
    """Lead-sync figures the dashboard needs to tell the causes of a delay apart (see ops/sync_health.py). Indexed counts only."""
    from .. import lead_sync, resilience, webhooks
    from ..models import LeadSyncEvent, WebhookConfig
    from . import sync_health

    day, week = now_dt - datetime.timedelta(days=1), now_dt - datetime.timedelta(days=7)
    out = {
        "sync_processing": LeadSyncEvent.objects.filter(status=LeadSyncEvent.PROCESSING).count(),
        "sync_retrying": LeadSyncEvent.objects.filter(status=LeadSyncEvent.PENDING, attempts__gte=1).count(),
        "sync_due": LeadSyncEvent.objects.filter(status=LeadSyncEvent.PENDING, next_attempt_at__lte=now_dt).count(),
        "sync_completed_24h": LeadSyncEvent.objects.filter(status=LeadSyncEvent.SUCCESS, finished_at__gte=day).count(),
        "sync_failed_recent": LeadSyncEvent.objects.filter(status=LeadSyncEvent.FAILED, finished_at__gte=week).count(),
    }
    beat = shared.read(lead_sync.HEARTBEAT_KEY, include_expired=True)
    out["sync_worker_age_s"] = (time.time() - float(beat["at"])) if beat and beat.get("at") else 10 ** 9
    out["sync_worker_source"] = (beat or {}).get("source", "")
    resolved = webhooks.resolve(webhooks.LEAD_SYNC)
    out["sync_enabled"] = resolved.usable
    row = WebhookConfig.objects.filter(key=webhooks.LEAD_SYNC).first()

    def age(moment):
        return (now_dt - moment).total_seconds() if moment else None

    out["sync_last_success_age_s"] = age(row.last_success_at) if row else None
    out["sync_last_failure_age_s"] = age(row.last_error_at) if row else None
    out["sync_breaker_open"] = not resilience.before_call("n8n", peek=True).allowed
    out["sync_n8n_failing"] = sync_health.n8n_failing(
        out["sync_last_success_age_s"], out["sync_last_failure_age_s"], out["sync_breaker_open"])
    return out


def backlog():
    """Counts that show work piling up. Every query is a cheap indexed count; failures yield zeros."""
    out = {"jobs_queued": 0, "jobs_stalled": 0, "imports_stalled": 0, "sync_pending": 0, "sync_failed": 0}
    try:
        from .. import jobs
        from ..models import BackgroundJob, ImportBatch, LeadSyncEvent

        out["jobs_queued"] = BackgroundJob.objects.filter(status=BackgroundJob.STATUS_QUEUED).count()
        running = BackgroundJob.objects.filter(status__in=[BackgroundJob.STATUS_QUEUED, BackgroundJob.STATUS_RUNNING])[:200]
        out["jobs_stalled"] = sum(1 for j in running if jobs.is_stalled(j))
        out["imports_stalled"] = sum(1 for b in ImportBatch.objects.filter(
            status__in=[ImportBatch.STATUS_ANALYZING, ImportBatch.STATUS_IMPORTING])[:50] if b.is_stalled)
        now_dt = timezone.now()
        oldest = BackgroundJob.objects.filter(status=BackgroundJob.STATUS_QUEUED).order_by("created_at").values_list("created_at", flat=True).first()
        out["jobs_oldest_age_s"] = (now_dt - oldest).total_seconds() if oldest else 0
        out["deferred_queued"] = BackgroundJob.objects.filter(
            kind="export", status__in=[BackgroundJob.STATUS_QUEUED, BackgroundJob.STATUS_RUNNING]).count()
        due = LeadSyncEvent.objects.filter(status=LeadSyncEvent.PENDING, next_attempt_at__lte=now_dt).order_by(
            "next_attempt_at").values_list("next_attempt_at", flat=True).first()
        out["sync_oldest_age_s"] = (now_dt - due).total_seconds() if due else 0
        if getattr(settings, "CRM_JOBS_MODE", "thread") == "worker":
            beat = shared.read("worker:run_jobs", include_expired=True)
            out["worker_age_s"] = (time.time() - beat["at"]) if beat and beat.get("at") else 10 ** 9
        out["sync_pending"] = LeadSyncEvent.objects.filter(status=LeadSyncEvent.PENDING).count()
        out["sync_failed"] = LeadSyncEvent.objects.filter(status=LeadSyncEvent.FAILED).count()
        out.update(_sync_detail(now_dt))
    except Exception:  # noqa: BLE001
        pass
    try:                                    # WhatsApp -> n8n forward outbox (engage app): read-only, indexed counts
        from engage.models import WhatsAppForwardDelivery as WA

        now_dt = timezone.now()
        out["wa_pending"] = WA.objects.filter(status="pending").count()
        out["wa_failed"] = WA.objects.filter(status__in=["failed", "unconfirmed"]).count()
        wa_due = WA.objects.filter(status="pending", next_attempt_at__lte=now_dt).order_by(
            "next_attempt_at").values_list("next_attempt_at", flat=True).first()
        out["wa_oldest_age_s"] = (now_dt - wa_due).total_seconds() if wa_due else 0
    except Exception:  # noqa: BLE001 - engage not installed / table missing: simply no WhatsApp figures
        pass
    return out


def take_snapshot(now=None, include_db=True):
    now = now or time.time()
    snap = {"time": now, "pid": os.getpid(), "requests": collector.summary(now=now), "resources": read_resources()}
    snap["db"] = db_health() if include_db else {"ok": True, "latency_ms": None}
    snap["backlog"] = backlog() if include_db else {}
    snap["pg"] = pg_stats() if include_db else {}
    snap["queries"] = {"top": query_stats.top(5), "nplus1": query_stats.nplus1(int(config.get("OPS_WINDOW_SECONDS")), now)}
    try:
        from .. import cache_utils, resilience
        from . import actions, workload

        snap["integrations"] = resilience.status()
        snap["kill_switch"] = actions.kill_switch_on()

        snap["cache"] = cache_utils.stats()
        snap["workload"] = {"deferred_total": workload.shed_total["count"]}
    except Exception:  # noqa: BLE001
        snap["cache"], snap["workload"] = {}, {}
    return snap
