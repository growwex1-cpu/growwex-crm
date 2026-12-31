"""
Versioned, bounded operating policy.

Method (honest description): a rule-based FEEDBACK CONTROLLER, not machine learning. Each automatic mitigation records
the metrics before it; after a waiting period the same metrics are measured again and the outcome is classed as
improved / neutral / worse. The controller then moves ONE bounded parameter by ONE step (improved -> go further,
worse -> back off) at most once per cooldown. No model is trained, nothing is fitted to customer data; the inputs are
aggregate latency/error numbers only.

Safety: every parameter has hard min/max bounds; a change is a single step; changes are rate-limited; each change
is a versioned Audit Log entry (`ops_policy_change`) holding the old values, new values, reason and predicted effect,
so the full history is visible and any version can be restored (`rollback_to`). Nothing here can touch code, schema,
secrets, environment or deployment.
"""
import datetime

from django.core.cache import cache
from django.utils import timezone

from . import config

CACHE_KEY = "crm:ops:policy:v1"
CACHE_SECONDS = 60


def bounds():
    return {
        "ttl_multiplier": (1, int(config.get("OPS_TTL_MULTIPLIER_MAX")), int(config.get("OPS_TTL_MULTIPLIER"))),
        "shed_admit_every": (2, 10, int(config.get("OPS_SHED_ADMIT_EVERY"))),
    }


def defaults():
    return {k: v[2] for k, v in bounds().items()}


def _clamp(params):
    b = bounds()
    out = defaults()
    for k, (lo, hi, _d) in b.items():
        if k in params:
            try:
                out[k] = max(lo, min(hi, int(params[k])))
            except (TypeError, ValueError):
                pass
    return out


def _last_entry():
    from ..models import AuditLog

    return AuditLog.objects.filter(action="ops_policy_change").order_by("-created_at", "-pk").first()


def current():
    """{"version": n, "ttl_multiplier": .., "shed_admit_every": ..}. Cached 60 s; falls back to the defaults."""
    try:
        hit = cache.get(CACHE_KEY)
        if hit:
            return hit
    except Exception:  # noqa: BLE001
        pass
    try:
        entry = _last_entry()
        value = {"version": entry.details.get("version", 0), **_clamp(entry.details.get("params", {}))} if entry else {"version": 0, **defaults()}
    except Exception:  # noqa: BLE001 - a missing table etc. must never break a request
        return {"version": 0, **defaults()}
    try:
        cache.set(CACHE_KEY, value, CACHE_SECONDS)
    except Exception:  # noqa: BLE001
        pass
    return value


def history(limit=10):
    from ..models import AuditLog

    return list(AuditLog.objects.filter(action="ops_policy_change").order_by("-created_at", "-pk")[:limit])


def change(new_params, reason, predicted="", user=None, automatic=True, observed=None):
    """Apply a bounded change. Automatic changes move each parameter by at most one step and respect the cooldown.
    Returns (changed: bool, message)."""
    from .. import services
    from . import actions

    if automatic and actions.kill_switch_on():
        return False, "kill switch"
    cur = current()
    target = _clamp({**{k: cur[k] for k in bounds()}, **new_params})
    if automatic:
        for k in bounds():
            step = target[k] - cur[k]
            target[k] = cur[k] + (1 if step > 0 else -1 if step < 0 else 0)      # rate-of-change limit: one step
        last = _last_entry()
        if last is not None and last.details.get("automatic", True) and \
                (timezone.now() - last.created_at).total_seconds() < int(config.get("OPS_POLICY_COOLDOWN_SECONDS")):
            return False, "policy cooldown"
    if all(target[k] == cur[k] for k in bounds()):
        return False, "no change within bounds"
    version = int(cur.get("version", 0)) + 1
    services.log_audit(user, "ops_policy_change", f"Policy v{version}: {reason}"[:300],
                       {"version": version, "params": target, "previous": {k: cur[k] for k in bounds()}, "reason": reason[:300],
                        "predicted": predicted[:200], "observed": observed, "automatic": automatic}, "ops", f"policy-v{version}")
    try:
        cache.delete(CACHE_KEY)
    except Exception:  # noqa: BLE001
        pass
    return True, f"policy v{version}"


def rollback_to(version, user=None):
    """Restore the parameters of an earlier version as a NEW version (history is never rewritten)."""
    for entry in history(50):
        if entry.details.get("version") == version:
            return change(entry.details["params"], f"rollback to v{version}", user=user, automatic=False)
    if version == 0:
        return change(defaults(), "rollback to defaults", user=user, automatic=False)
    return False, "unknown version"
