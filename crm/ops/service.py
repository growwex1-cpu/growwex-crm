"""Orchestration: snapshot -> findings -> (rate-limited) audit events -> allow-listed mitigation -> optional AI advice."""
import datetime
import logging
import threading
import time

from django.db import connection
from django.utils import timezone

from . import actions, ai, analyzer, config, metrics, shared

logger = logging.getLogger("crm.ops")

_state_lock = threading.Lock()
_state = {"last": 0.0, "running": False}


def _events_last_hour():
    from ..models import AuditLog

    return AuditLog.objects.filter(action="ops_diagnostic", created_at__gte=timezone.now() - datetime.timedelta(hours=1)).count()


def _record(findings, snap):
    """Writes one audit entry per finding, at most one per cooldown per finding code and OPS_EVENTS_PER_HOUR_MAX per
    hour in total (the cooldown and the cap are read from the database, so they hold across worker processes)."""
    from .. import services
    from ..models import AuditLog

    recorded = []
    cooldown_since = timezone.now() - datetime.timedelta(seconds=int(config.get("OPS_COOLDOWN_SECONDS")))
    budget = int(config.get("OPS_EVENTS_PER_HOUR_MAX")) - _events_last_hour()
    for f in findings:
        if f.severity == analyzer.INFO or budget <= 0:
            continue
        if AuditLog.objects.filter(action="ops_diagnostic", target_id=f.code, created_at__gte=cooldown_since).exists():
            continue
        services.log_audit(None, "ops_diagnostic", f"[{f.severity}] {f.title}",
                           {**f.as_dict(), "pid": snap.get("pid")}, "ops", f.code)
        recorded.append(f.code)
        budget -= 1
    return recorded


def _brief(snap):
    r = snap.get("requests", {})
    return {"p95_ms": r.get("p95_ms"), "error_rate": r.get("error_rate", 0.0), "count": r.get("count", 0)}


def _candidates(findings):
    """action name -> the finding that triggers it (deterministic preconditions from the registry)."""
    out = {}
    for f in findings:
        if f.action in actions.ALLOWED:
            out.setdefault(f.action, f)
        for name, meta in actions.ALLOWED.items():
            if meta.get("via_analyzer"):
                continue                      # this action is only ever triggered by an explicit analyzer decision
            need = meta["triggers"].get(f.code)
            if need and analyzer.SEVERITY_ORDER[f.severity] >= actions.SEVERITY_RANK[need]:
                out.setdefault(name, f)
    return out


def _evaluate(snap, result, only=None, force=False):
    """Judge earlier automatic actions after OPS_EVAL_AFTER_SECONDS: compare predicted vs observed, roll back harm,
    escalate, and let the bounded controller take one step."""
    from . import policy

    enough = snap.get("requests", {}).get("count", 0) >= int(config.get("OPS_MIN_SAMPLES"))
    for name in actions.ALLOWED:
        if only and name != only:
            continue
        pending = actions.pending_evaluation(name)
        if not pending or not enough or (not force and time.time() - pending["at"] < int(config.get("OPS_EVAL_AFTER_SECONDS"))):
            continue
        before, after = pending["before"], _brief(snap)
        outcome = actions.judge(before, after)
        actions.clear_evaluation(name)
        from .. import services

        services.log_audit(None, "ops_action_evaluated", f"{actions.ALLOWED[name]['label']}: {outcome}",
                           {"action": name, "outcome": outcome, "predicted": "p95 improves by >= 10%", "before": before,
                            "observed": after}, "ops", name)
        result["evaluated"].append({"action": name, "outcome": outcome})
        step = {"extend_report_cache": "ttl_multiplier", "defer_heavy_requests": "shed_admit_every"}[name]
        cur = policy.current()[step]
        if outcome == "worse":
            if actions.rollback(name, reason="measured outcome was worse"):
                result["rolled_back"].append(name)
            actions.escalate(f"{actions.ALLOWED[name]['label']} made things worse and was rolled back - please review",
                             {"action": name, "before": before, "observed": after})
            # back off: cache longer is not the answer / admit more heavy requests
            policy.change({step: cur - 1}, f"{name} was worse", "restore the previous behaviour", observed=after)
        elif outcome == "improved":
            policy.change({step: cur + 1}, f"{name} helped", "a further small step may help again", observed=after)


def run_diagnostics(now=None, use_ai=None, snapshot=None):
    """Never raises. Returns {"snapshot", "findings", "recorded", "mitigations", "rolled_back", "evaluated", "ai": {...}}."""
    result = {"snapshot": None, "findings": [], "recorded": [], "mitigations": [], "rolled_back": [], "evaluated": [], "ai": {}}
    try:
        snap = snapshot if snapshot is not None else metrics.take_snapshot(now)
        killed = actions.kill_switch_on()
        prev_levels = (shared.read("levels") or {}).get("levels", {})
        snap.setdefault("prev_levels", prev_levels)                     # hysteresis memory, shared by all instances
        findings = analyzer.analyze(snap)
        if snap.get("levels_out"):
            shared.write("levels", {"levels": {**prev_levels, **snap["levels_out"]}})
        result.update(snapshot=snap, findings=findings)
        result["recorded"] = _record(findings, snap)

        wanted = _candidates(findings)
        for name in actions.ALLOWED:
            if killed:
                break                                                   # kill switch: measure and record, never act
            seen = actions.confirm(name, name in wanted)               # consecutive runs in which the condition held
            if name in wanted and seen >= int(config.get("OPS_CONFIRMATIONS")):
                ok, msg = actions.apply(name, user=None, reason=wanted[name].title, automatic=True, before=_brief(snap))
                if ok:
                    result["mitigations"].append({"action": name, "message": msg})
        if not killed:
            _evaluate(snap, result)                                     # judge actions whose waiting period is over
        enough = snap.get("requests", {}).get("count", 0) >= int(config.get("OPS_MIN_SAMPLES"))
        if enough and not killed:   # early rollback of AUTOMATIC mitigations once nothing asks for them any more
            for name in actions.active():
                if name not in wanted and actions.origin(name) == "auto":
                    _evaluate(snap, result, only=name, force=True)        # recovery counts as evidence: judge it first
                    if actions.rollback(name, reason="metrics recovered"):
                        result["rolled_back"].append(name)
                    actions.clear_evaluation(name)

        try:                                                            # keep the deferred-export queue moving and tidy
            from .. import deferred

            result["deferred"] = {"recovered": deferred.recover_stuck(), "purged": deferred.purge_expired(),
                                  "started": deferred.drain()}
        except Exception:  # noqa: BLE001
            logger.exception("deferred queue maintenance failed")
        advisable = [f for f in findings if f.severity != analyzer.INFO]
        if advisable and (use_ai if use_ai is not None else ai.configured()):
            from .. import services

            text, meta = ai.advise(snap, advisable)
            result["ai"] = {"text": text, **meta}
            if text:
                services.log_audit(None, "ops_ai_advice", "AI advice (advisory only): " + text.splitlines()[0][:150],
                                   {"advice": text, "model": meta.get("model"), "provider": meta.get("provider"),
                                    "executed": False}, "ops", "ai")
            elif meta.get("failed"):
                services.log_audit(None, "ops_ai_failed", f"AI advice unavailable: {meta.get('reason', '')}"[:300],
                                   {"reason": meta.get("reason"), "model": meta.get("model")}, "ops", "ai")
    except Exception:  # noqa: BLE001 - diagnostics must never take the CRM down
        logger.exception("Diagnostics run failed")
        result["error"] = True
    return result


def reset_background_state():
    with _state_lock:
        _state.update(last=0.0, running=False)


def _background():
    try:
        run_diagnostics()
    except Exception:  # noqa: BLE001
        logger.exception("Background diagnostics failed")
    finally:
        connection.close()
        with _state_lock:
            _state["running"] = False


def maybe_run_in_background(now=None):
    """Called opportunistically after requests. Opt-in (OPS_AUTO_ANALYZE); at most one run per interval per
    process; runs in a short-lived daemon thread so no user request waits for it. Losing it on a restart is harmless."""
    if not config.get("OPS_AUTO_ANALYZE") or actions.kill_switch_on():
        return False
    now = now if now is not None else time.time()
    interval = int(config.get("OPS_ANALYZE_INTERVAL_SECONDS"))
    with _state_lock:
        if _state["running"] or now - _state["last"] < interval:
            return False
        _state.update(last=now, running=True)
    if not shared.add("analyze", interval, now):          # several instances: exactly one of them analyses per interval
        with _state_lock:
            _state["running"] = False
        return False
    threading.Thread(target=_background, daemon=True, name="crm-ops-diagnostics").start()
    return True
