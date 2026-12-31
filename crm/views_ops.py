"""Admin 'Operations' dashboard (autonomous reliability manager) and an unauthenticated health check.

Access: every part of the dashboard, including all controls (run diagnostics, kill switch, apply / roll back a
mitigation, restore a policy version, reset a circuit), is admin-only and enforced on the server by ``admin_required``
(admin-level staff or Super Admin). All state-changing controls are POST + CSRF; only allow-listed names are accepted.
"""
import datetime
import time

from django.core.exceptions import PermissionDenied
from django.http import Http404
from tenancy.access import is_platform_owner
from django.contrib import messages
from django.db import connection
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET

from . import resilience
from .decorators import active_account_required, admin_required
from .models import AuditLog
from .ops import actions, ai, analyzer, config, metrics, policy, service, shared

# Audit-log events written by the engine, grouped for the dashboard.
ACTION_EVENTS = ("ops_mitigation_applied", "ops_mitigation_rolled_back", "ops_action_evaluated", "ops_escalation",
                 "ops_circuit_opened", "ops_circuit_closed", "ops_kill_switch")
AI_EVENTS = ("ops_ai_advice", "ops_ai_failed")


@require_GET
def healthz(request):
    """Liveness + database check for the hosting platform's health probe. Reveals nothing but ok/not ok."""
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
    except Exception:  # noqa: BLE001
        return JsonResponse({"status": "error"}, status=503)
    return JsonResponse({"status": "ok"})


def _gauges(resources):
    """Used-percent figures (0-100) for the CPU / memory / disk meters; missing readings are simply omitted."""
    out = {}
    if resources.get("load_per_cpu") is not None:
        out["cpu_pct"] = min(100.0, round(resources["load_per_cpu"] * 100.0, 1))
    if resources.get("mem_available_pct") is not None:
        out["mem_used_pct"] = round(100.0 - resources["mem_available_pct"], 1)
    if resources.get("disk_free_pct") is not None:
        out["disk_used_pct"] = round(100.0 - resources["disk_free_pct"], 1)
    return out


def _tones(resources):
    """ok / warn / bad for the three resource meters, using the same thresholds as the analyzer."""
    def high(value, warn, crit):            # "too HIGH is bad" (CPU load per core)
        return "ok" if value is None else "bad" if value >= crit else "warn" if value >= warn else "ok"

    def low(value, warn, crit):             # "too LOW is bad" (available memory, free disk)
        return "ok" if value is None else "bad" if value <= crit else "warn" if value <= warn else "ok"

    load = resources.get("load_per_cpu")
    return {
        "cpu": high(load, config.get("OPS_LOAD_PER_CPU_WARN"), config.get("OPS_LOAD_PER_CPU_WARN") * 2),
        "mem": low(resources.get("mem_available_pct"), config.get("OPS_MEM_AVAILABLE_WARN_PCT"), config.get("OPS_MEM_AVAILABLE_CRIT_PCT")),
        "disk": low(resources.get("disk_free_pct"), config.get("OPS_DISK_FREE_WARN_PCT"), config.get("OPS_DISK_FREE_CRIT_PCT")),
    }


def _age(seconds):
    if seconds is None:
        return "–"
    if seconds < 90:
        return f"{int(seconds)} s"
    return f"{seconds / 60:.0f} min"


def _ago(seconds):
    return "never" if seconds is None else f"{_age(seconds)} ago"


def _sync_rows(bl, count_tone, age_tone):
    """Lead-sync panel. A row is red/amber only when something is actually wrong: pending events alone are normal."""
    from .ops import sync_health

    kind = sync_health.classify(bl, warn_age_s=config.get("OPS_QUEUE_AGE_WARN_SECONDS"), stale_after=config.get("OPS_WORKER_STALE_SECONDS"))
    worker_age = bl.get("sync_worker_age_s")
    worker_txt = "never seen" if worker_age is None or worker_age >= 10 ** 8 else _ago(worker_age)
    if bl.get("sync_enabled") is False:
        n8n_txt, n8n_tone, n8n_hint = "Off or not configured", "warn", "Settings \u2192 Integrations \u2192 n8n Automation"
    elif bl.get("sync_breaker_open"):
        n8n_txt, n8n_tone, n8n_hint = "Paused (failing)", "bad", "circuit breaker open: retries resume automatically"
    elif bl.get("sync_n8n_failing"):
        n8n_txt, n8n_tone, n8n_hint = "Recent deliveries failed", "bad", "see Last failed sync"
    elif bl.get("sync_last_success_age_s") is None:
        n8n_txt, n8n_tone, n8n_hint = "No delivery yet", "ok", "press Test Connection in Settings"
    else:
        n8n_txt, n8n_tone, n8n_hint = "Connected", "ok", "last delivery succeeded"
    state = {"ok": ("Healthy", "ok", ""), "workflow_disabled": ("Workflow off", "warn", "events wait on purpose"),
             "worker_stopped": ("Worker stopped", "bad", "nothing is draining the queue"),
             "n8n_unreachable": ("n8n unreachable", "bad", "worker is running; deliveries fail"),
             "retrying": ("Events retrying", "warn", "automatic, with back-off"),
             "delayed": ("Queue delayed", "warn", "worker alive, nothing failing")}[kind]
    return [
        ("Lead sync status", state[0], state[1], state[2]),
        ("Lead sync pending", bl.get("sync_pending", 0), count_tone(bl.get("sync_pending", 0), config.get("OPS_SYNC_BACKLOG_WARN")), "Google Sheets / automation"),
        ("Lead sync processing", bl.get("sync_processing", 0), "ok", "being sent right now"),
        ("Lead sync retrying", bl.get("sync_retrying", 0), "warn" if bl.get("sync_retrying") else "ok", "failed before, next try scheduled"),
        ("Lead sync completed (24 h)", bl.get("sync_completed_24h", 0), "ok", ""),
        ("Lead sync gave up (7 days)", bl.get("sync_failed_recent", 0), "warn" if bl.get("sync_failed_recent") else "ok",
         f"{bl.get('sync_failed', 0)} in total; kept for review, never deleted"),
        ("Oldest due lead sync", _age(bl.get("sync_oldest_age_s")), age_tone(bl.get("sync_oldest_age_s") or 0), "waiting since it became due"),
        ("Last successful sync", _ago(bl.get("sync_last_success_age_s")), "ok", ""),
        ("Last failed sync", _ago(bl.get("sync_last_failure_age_s")), "ok" if not bl.get("sync_n8n_failing") else "bad", ""),
        ("Lead sync worker heartbeat", worker_txt, "bad" if kind == "worker_stopped" else "ok",
         "process_lead_sync worker or the web fallback" + (f" ({bl['sync_worker_source']})" if bl.get("sync_worker_source") else "")),
        ("n8n connectivity", n8n_txt, n8n_tone, n8n_hint),
    ]


def _queue_rows(bl):
    """(label, value, tone, hint) rows for the queue / synchronisation panel. Tones reuse the analyzer's thresholds."""
    c = config.get

    def count_tone(value, warn):
        return "bad" if warn and value >= warn * 2 else "warn" if warn and value >= warn else "ok"

    def age_tone(seconds):
        return ("bad" if seconds >= c("OPS_QUEUE_AGE_CRIT_SECONDS") else "warn" if seconds >= c("OPS_QUEUE_AGE_WARN_SECONDS") else "ok")

    rows = [
        ("Background jobs waiting", bl.get("jobs_queued", 0), count_tone(bl.get("jobs_queued", 0), c("OPS_JOB_BACKLOG_WARN")), "bulk actions and queued exports"),
        ("Oldest waiting job", _age(bl.get("jobs_oldest_age_s")), age_tone(bl.get("jobs_oldest_age_s") or 0), ""),
        ("Stalled jobs", bl.get("jobs_stalled", 0), "bad" if bl.get("jobs_stalled") else "ok", "no progress for 15+ min"),
        ("Stalled imports", bl.get("imports_stalled", 0), "bad" if bl.get("imports_stalled") else "ok", ""),
        ("Deferred exports queued", bl.get("deferred_queued", 0), count_tone(bl.get("deferred_queued", 0), 0.8 * c("OPS_DEFERRED_MAX_QUEUE")), "queued while the server is under pressure"),
    ]
    rows += _sync_rows(bl, count_tone, age_tone)
    if "wa_pending" in bl:
        rows += [
            ("WhatsApp forwards pending", bl.get("wa_pending", 0), "ok", "WhatsApp to n8n outbox"),
            ("WhatsApp forwards failed / unconfirmed", bl.get("wa_failed", 0),
             "warn" if bl.get("wa_failed", 0) >= c("OPS_WA_FAILED_WARN") else "ok", "retry from Engage > WhatsApp Cloud API"),
            ("Oldest due WhatsApp forward", _age(bl.get("wa_oldest_age_s")), age_tone(bl.get("wa_oldest_age_s") or 0), ""),
        ]
    if "worker_age_s" in bl:
        stale = bl["worker_age_s"] >= c("OPS_WORKER_STALE_SECONDS")
        rows.append(("Job worker last seen", _age(bl["worker_age_s"]) if bl["worker_age_s"] < 10 ** 8 else "never",
                     "bad" if stale and bl.get("jobs_queued") else "warn" if stale else "ok", "CRM_JOBS_MODE=worker"))
    return rows


@admin_required
@active_account_required
def ops_dashboard(request):
    if not is_platform_owner(request.user):   # platform-wide data: organisation admins must never see it
        raise PermissionDenied("You do not have access to this page.")
    if request.method == "POST":
        return _handle_post(request)
    snap = metrics.take_snapshot()
    findings = analyzer.analyze(snap)
    recent = list(AuditLog.objects.filter(action__startswith="ops_").order_by("-created_at", "-pk")[:120])
    day_ago = timezone.now() - datetime.timedelta(days=1)
    gauges = _gauges(snap.get("resources", {}))
    backlog = snap.get("backlog", {})
    pg = snap.get("pg") or {}
    return render(request, "ops/dashboard.html", {
        "snap": snap, "findings": findings, "active_page": "ops",
        "critical_count": sum(1 for f in findings if f.severity == analyzer.CRITICAL),
        "warning_count": sum(1 for f in findings if f.severity == analyzer.WARN),
        "gauges": gauges,
        "tones": _tones(snap.get("resources", {})),
        "pg_conn_pct": round(pg["connections"] * 100.0 / pg["max_connections"], 1) if pg.get("max_connections") else None,
        "action_history": [e for e in recent if e.action in ACTION_EVENTS][:10],
        "diagnostic_events": [e for e in recent if e.action == "ops_diagnostic"][:10],
        "ai_events": [e for e in recent if e.action in AI_EVENTS][:5],
        "escalations": [e for e in recent if e.action == "ops_escalation" and e.created_at >= day_ago][:5],
        "mitigations": [{"name": n, **meta, "active": actions.is_active(n), "origin": actions.origin(n)}
                        for n, meta in actions.ALLOWED.items()],
        "settings_view": config.snapshot(), "ai_configured": ai.configured(),
        "snapshot_age": int(time.time() - snap["time"]),
        "policy": policy.current(), "policy_history": policy.history(8),
        "not_automatable": actions.NOT_AUTOMATABLE, "kill_switch": actions.kill_switch_on(),
        "kill_switch_env": bool(config.get("OPS_KILL_SWITCH")), "integrations": resilience.status(),
        "backlog": backlog,
        "queue_rows": _queue_rows(backlog),
        "error_pct": round((snap.get("requests", {}).get("error_rate") or 0) * 100, 2),
        "db_share_pct": round((snap.get("requests", {}).get("db_share") or 0) * 100),
        "cache_rows": [{"ns": ns, "hits": st["hits"], "misses": st["misses"], "pct": round(st["hit_rate"] * 100)}
                       for ns, st in sorted((snap.get("cache") or {}).items())],
        "mitigation_seconds": config.get("OPS_MITIGATION_SECONDS"),
    })


def _handle_post(request):
    op = request.POST.get("op", "")
    if op == "run":
        result = service.run_diagnostics(use_ai=True if ai.configured() else False)
        n = len([f for f in result["findings"] if f.severity != analyzer.INFO])
        messages.success(request, f"Diagnostics finished: {n} finding(s) need attention." if n else "Diagnostics finished: nothing needs attention.")
        if result["ai"].get("reason") and not result["ai"].get("text") and ai.configured():
            messages.info(request, "AI advice not produced: " + result["ai"]["reason"])
    elif op == "kill_switch":
        on = request.POST.get("state") == "on"
        actions.set_kill_switch(on, user=request.user, reason="set from the Operations page")
        shared.reset_local()
        messages.success(request, "Autonomous operations are now OFF (kill switch)." if on else "Autonomous operations are ON again.")
    elif op == "circuit_reset":
        name = request.POST.get("name", "")
        if name in resilience.KNOWN:
            resilience.reset(name, user=request.user)
            messages.success(request, f"{name} circuit reset.")
    elif op == "policy_rollback":
        version = request.POST.get("version", "")
        ok, msg = policy.rollback_to(int(version), user=request.user) if version.isascii() and version.isdigit() else (False, "bad version")
        (messages.success if ok else messages.error)(request, f"Policy restored ({msg})." if ok else f"Not restored: {msg}.")
    elif op in ("apply", "rollback"):
        name = request.POST.get("action", "")
        if op == "apply":
            ok, msg = actions.apply(name, user=request.user, reason="applied from the Operations page")
        else:
            ok = actions.rollback(name, user=request.user, reason="rolled back by an admin")
            msg = "Rolled back." if ok else "Nothing to roll back."
        (messages.success if ok else messages.error)(request, msg)
    return redirect("ops_dashboard")
