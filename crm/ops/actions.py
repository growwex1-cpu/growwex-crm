"""
The controlled autonomous-action framework: an explicit registry of the ONLY things the engine may ever do on its own.

Every entry states: when it may trigger (finding + minimum severity + required confirmations), what exactly it does,
its scope, duration (self-expiring = the default rollback), cooldown and daily cap, the success criterion that is
measured afterwards, how it is rolled back and how a failure is escalated. Actions are low-risk and reversible; all
high-impact operations are listed in NOT_AUTOMATABLE and have no code path here at all.
"""
import datetime
import logging
import time

from django.utils import timezone

from . import config, shared

logger = logging.getLogger("crm.ops")

# Never performed by this engine, whatever any finding, policy or AI text says. Requires a human + your pipeline.
NOT_AUTOMATABLE = (
    "schema_change", "migration", "source_code_change", "delete_data", "secret_change", "env_change",
    "deployment", "infrastructure_spend", "arbitrary_sql", "shell_command",
)

SUCCESS = "p95 latency not worse by more than OPS_EVAL_WORSE_RATIO and 5xx rate not up by more than 2 points; judged OPS_EVAL_AFTER_SECONDS later"

ALLOWED = {
    "extend_report_cache": {
        "label": "Lengthen the admin report cache",
        "effect": "Cached admin analytics/dashboard aggregates are reused for longer (TTL x the policy's ttl_multiplier). "
                  "Those pages may be a few minutes older. Nothing is deleted or changed.",
        "risk": "low", "triggers": {"latency_high": "warning"}, "via_analyzer": True,
        "scope": "namespaces analytics_perf and analytics_docs only", "duration_setting": "OPS_MITIGATION_SECONDS",
        "success": SUCCESS, "rollback": "expires by itself; admin button; early rollback when metrics recover or the outcome is 'worse'",
        "escalation": "ops_escalation audit event + dashboard banner", "requires_approval": False,
    },
    "defer_heavy_requests": {
        "label": "Defer heavy read-only requests",
        "effect": "While active, only GET/HEAD requests to routes classified HEAVY (exports, admin reports, audit log) get a "
                  "503 + Retry-After, except 1 in N which is always admitted (fair share). Logins, writes, lead creation, call "
                  "sync, attendance and activity signals are never affected.",
        "risk": "low", "triggers": {"latency_high": "critical", "memory_low": "critical", "db_latency_high": "critical",
                                    "db_connections_high": "warning"}, "via_analyzer": False,
        "scope": "HEAVY-class GET/HEAD routes (crm/ops/workload.py)", "duration_setting": "OPS_SHED_SECONDS",
        "success": SUCCESS, "rollback": "expires by itself (default 5 min); admin button; early rollback when metrics recover or the outcome is 'worse'",
        "escalation": "ops_escalation audit event + dashboard banner", "requires_approval": False,
    },
}
SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}
SHED = "defer_heavy_requests"


# ---------------------------------------------------------------- kill switch
def kill_switch_on():
    """True when autonomous behaviour must be OFF: the OPS_KILL_SWITCH environment/setting (deploy level, an admin cannot
    clear it from the app) or the shared switch an admin can flip on the Diagnostics page / `manage.py ops_kill_switch`."""
    if config.get("OPS_KILL_SWITCH"):
        return True
    row = shared.read("kill")
    return bool(row and row.get("on"))


def set_kill_switch(on, user=None, reason=""):
    shared.write("kill", {"on": bool(on), "by": getattr(user, "pk", None), "at": time.time(), "reason": reason[:200]})
    _audit(user, "ops_kill_switch", f"Autonomous operations switched {'OFF (kill switch on)' if on else 'ON again'}",
           {"action": "kill_switch", "on": bool(on), "reason": reason[:200]})
    return bool(on)


# ---------------------------------------------------------------- flags (shared across instances)
def _flag(name):
    return shared.read("flag:" + name, include_expired=True)


def is_active(name):
    """Active = applied, not rolled back, not expired, and the kill switch is off. Read from shared state, so every
    instance agrees (within OPS_SHARED_CACHE_SECONDS)."""
    row = _flag(name)
    if not row or row.get("ended") is not None or row.get("until", 0) <= time.time():
        return False
    return not kill_switch_on()


def origin(name):
    """"auto", "manual" or None - automatic mitigations are rolled back early when conditions recover."""
    return (_flag(name) or {}).get("origin") if is_active(name) else None


def shedding_active():
    return is_active(SHED)


def shed_state(now=None):
    """None | ("shed", admit_every) | ("recover", fraction).

    shed    - the defer mitigation is active: 1 in `admit_every` heavy requests is admitted (fair share).
    recover - it has just ended: admission ramps up gradually (OPS_RECOVERY_STEPS stages of OPS_RECOVERY_STEP_SECONDS)
              from the shed fraction to 100 %, instead of releasing all the deferred demand at once.
    """
    if kill_switch_on():
        return None
    now = time.time() if now is None else now
    row = _flag(SHED)
    if not row:
        return None
    from . import policy

    admit_every = int(policy.current()["shed_admit_every"])
    if row.get("ended") is None and row.get("until", 0) > now:
        return ("shed", admit_every)
    start = row.get("ended") or row.get("until", 0)
    steps, step_s = int(config.get("OPS_RECOVERY_STEPS")), float(config.get("OPS_RECOVERY_STEP_SECONDS"))
    stage = int((now - start) / step_s) + 1 if step_s > 0 else steps + 1
    if stage > steps or start <= 0:
        return None
    f0 = 1.0 / max(1, admit_every)
    return ("recover", f0 + (1.0 - f0) * stage / (steps + 1))


def ttl_multiplier():
    """Used by cache_utils.cached(): 1 normally, the policy's ttl_multiplier while the mitigation is active."""
    if not is_active("extend_report_cache"):
        return 1
    from . import policy

    return int(policy.current()["ttl_multiplier"])


def active():
    return [n for n in ALLOWED if is_active(n)]


def _audit(user, action, summary, details):
    from .. import services

    services.log_audit(user, action, summary, details, "ops", str(details.get("action", "")))


def _applied_today():
    from ..models import AuditLog

    since = timezone.now() - datetime.timedelta(days=1)
    return AuditLog.objects.filter(action="ops_mitigation_applied", created_at__gte=since).count()


# ---------------------------------------------------------------- confidence: consecutive confirmations (shared)
def confirm(name, wanted):
    """Counts consecutive diagnostic runs in which the condition held; resets as soon as it does not."""
    key = "confirm:" + name
    if not wanted:
        shared.delete(key)
        return 0
    n = int((shared.read(key) or {}).get("n", 0)) + 1
    shared.write(key, {"n": n, "until": time.time() + 3600})
    return n


# ---------------------------------------------------------------- apply / rollback
def apply(name, user=None, reason="", automatic=False, before=None):
    """Returns (applied, message). Refuses anything not on the allow-list, during cooldown, over the daily cap, or while
    the kill switch is on (automatic only: an admin's explicit click is still honoured, but has no effect until the kill
    switch is cleared because is_active() is False meanwhile)."""
    if name not in ALLOWED or name in NOT_AUTOMATABLE:
        return False, "That action is not on the allow-list."
    meta = ALLOWED[name]
    if is_active(name):
        return False, "That mitigation is already active."
    if automatic:
        if kill_switch_on():
            return False, "The kill switch is on."
        if not config.get("OPS_AUTO_MITIGATION"):
            return False, "Automatic mitigation is switched off."
        if _applied_today() >= int(config.get("OPS_MITIGATION_MAX_PER_DAY")):
            return False, "Daily limit for automatic mitigations reached."
        if not shared.add("cooldown:" + name, int(config.get("OPS_MITIGATION_COOLDOWN_SECONDS"))):
            return False, "Cooling down after the previous mitigation."
    seconds = int(config.get(meta["duration_setting"]))
    now = time.time()
    if not shared.write("flag:" + name, {"origin": "auto" if automatic else "manual", "started": now,
                                         "until": now + seconds, "ended": None}):
        return False, "Shared state unavailable; nothing was changed."
    if automatic and before:
        shared.write("eval:" + name, {"at": now, "before": before, "until": now + seconds + 3600})
    until = timezone.now() + datetime.timedelta(seconds=seconds)
    _audit(user, "ops_mitigation_applied",
           f"{meta['label']} ({'automatic' if automatic else 'by an admin'}) until {until:%H:%M}",
           {"action": name, "automatic": automatic, "reason": reason[:300], "expires_in_seconds": seconds,
            "scope": meta["scope"], "success_criterion": meta["success"], "rollback": meta["rollback"], "before": before})
    return True, f"Applied. It expires by itself in {max(1, seconds // 60)} minutes."


def rollback(name, user=None, reason="conditions recovered"):
    """Ends an active mitigation now. The row is kept (ended=now) so a rolled-back deferral still ramps back gradually."""
    if name not in ALLOWED or not is_active(name):
        return False
    row = dict(_flag(name) or {})
    row["ended"] = time.time()
    if not shared.write("flag:" + name, row):
        return False
    _audit(user, "ops_mitigation_rolled_back", f"{ALLOWED[name]['label']} rolled back", {"action": name, "reason": reason[:300]})
    return True


# ---------------------------------------------------------------- success evaluation + escalation
def pending_evaluation(name):
    return shared.read("eval:" + name)


def clear_evaluation(name):
    shared.delete("eval:" + name)


def judge(before, after):
    """improved | neutral | worse, from aggregate numbers only."""
    b95, a95 = before.get("p95_ms"), after.get("p95_ms")
    if not b95 or a95 is None:
        return "neutral"
    worse = config.get("OPS_EVAL_WORSE_RATIO")
    if a95 >= b95 * worse or (after.get("error_rate", 0) - before.get("error_rate", 0)) >= 0.02:
        return "worse"
    if a95 <= b95 * config.get("OPS_EVAL_IMPROVE_RATIO"):
        return "improved"
    return "neutral"


def escalate(summary, details):
    """A failed/harmful automatic action is surfaced loudly (audit entry shown as a banner on the Diagnostics page)."""
    logger.error("OPS ESCALATION: %s", summary)
    _audit(None, "ops_escalation", summary[:300], {**details, "action": details.get("action", "")})
