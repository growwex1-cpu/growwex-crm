"""
Protection for calls to external services (audit KM-003, retry storms): a circuit breaker, a retry budget, exponential
backoff with jitter and latency tracking.

Scope: the application makes exactly ONE kind of outbound call - the n8n webhook (`n8n_integration.post_payload`) - and
Google Sheets and WhatsApp run INSIDE n8n, so one breaker named "n8n" protects all three paths. (If a direct integration
is added later, give it its own name and wrap it the same way.)

Guarantees
* Shared state: breaker state, probe claims and the retry budget live in the shared store (crm/ops/shared.py), so every
  Render instance sees the same breaker and the budget is enforced across instances (slight overshoot is possible).
* Nothing is dropped: when the breaker is open the caller keeps the event in its durable queue WITHOUT consuming a retry
  attempt (see lead_sync). Only infrastructure failures (timeouts, connection errors, 408/425/429/5xx) count; a 4xx caused
  by our own payload or configuration never opens the breaker.
* Closed -> open after OPS_CB_FAILURE_THRESHOLD consecutive failures; open for OPS_CB_OPEN_SECONDS doubling (with jitter)
  after each failed probe up to OPS_CB_OPEN_MAX_SECONDS; after the open period exactly ONE probe per OPS_CB_PROBE_SECONDS
  (claimed atomically across instances) decides: success closes it, failure re-opens it for longer.
* Fails open: if the shared store is unavailable the call is simply allowed. The kill switch disables the breaker and
  the budget entirely (pre-existing behaviour).
"""
import collections
import logging
import random
import threading
import time

from .ops import actions, config, shared

logger = logging.getLogger("crm.ops")
KNOWN = ("n8n",)


class Decision:
    __slots__ = ("allowed", "retry_after", "state", "probe")

    def __init__(self, allowed, retry_after=0.0, state="closed", probe=False):
        self.allowed, self.retry_after, self.state, self.probe = allowed, float(retry_after), state, probe


def _enabled():
    return bool(config.get("OPS_CIRCUIT_BREAKER_ENABLED")) and not actions.kill_switch_on()


def infrastructure_failure(status=None, exc=None):
    """Timeouts / connection errors (no HTTP status) and 408, 425, 429, 5xx. Not 400/401/403/404."""
    if status is None:
        return exc is not None
    return status in (408, 425, 429) or status >= 500


def jitter(seconds, spread=None):
    spread = float(config.get("OPS_RETRY_JITTER")) if spread is None else spread
    return seconds * random.uniform(1.0 - spread, 1.0 + spread) if spread > 0 else float(seconds)


def _row(name):
    return shared.read("cb:" + name, include_expired=True) or {}


def before_call(name, now=None, peek=False):
    """May a call be made right now? `peek` never consumes the half-open probe (use it to decide whether to even try)."""
    if not _enabled():
        return Decision(True, 0, "disabled")
    now = time.time() if now is None else now
    row = _row(name)
    if row.get("state") != "open":
        return Decision(True, 0, "closed")
    until = row.get("until", 0)
    if now < until:
        return Decision(False, until - now, "open")
    if peek:
        return Decision(True, 0, "half_open", probe=True)
    probe_s = int(config.get("OPS_CB_PROBE_SECONDS"))
    if shared.add("cbprobe:" + name, probe_s, now):
        return Decision(True, 0, "half_open", probe=True)
    return Decision(False, probe_s, "half_open")


def _open(name, open_count, reason, now):
    base, cap = float(config.get("OPS_CB_OPEN_SECONDS")), float(config.get("OPS_CB_OPEN_MAX_SECONDS"))
    seconds = min(cap, jitter(base * (2 ** (open_count - 1))))      # +/- OPS_RETRY_JITTER
    shared.write("cb:" + name, {"state": "open", "opened": now, "until": now + seconds, "open_count": open_count,
                                "failures": 0, "last_error": str(reason)[:80]})
    shared.delete("cbprobe:" + name)
    try:
        from . import services

        services.log_audit(None, "ops_circuit_opened", f"{name} circuit OPEN for {seconds:.0f}s ({reason})",
                           {"action": "circuit", "integration": name, "open_count": open_count, "seconds": round(seconds),
                            "reason": str(reason)[:80]}, "ops", name)
    except Exception:  # noqa: BLE001
        logger.warning("could not audit circuit opening")


def record_failure(name, status=None, exc=None, now=None):
    if not _enabled() or not infrastructure_failure(status, exc):
        return
    now = time.time() if now is None else now
    reason = type(exc).__name__ if exc is not None and status is None else f"HTTP {status}"
    row = _row(name)
    if row.get("state") == "open":
        if now < row.get("until", 0):
            return                                   # a straggler that was already in flight when it opened
        _open(name, int(row.get("open_count", 1)) + 1, reason, now)     # the probe failed: longer pause
        return
    failures = int(row.get("failures", 0)) + 1
    if failures >= int(config.get("OPS_CB_FAILURE_THRESHOLD")):
        _open(name, 1, reason, now)
    else:
        shared.write("cb:" + name, {"state": "closed", "failures": failures, "open_count": 0, "last_error": reason})


def record_success(name, now=None):
    if not _enabled():
        return
    now = time.time() if now is None else now
    row = _row(name)
    if row.get("state") == "open":
        shared.write("cb:" + name, {"state": "closed", "failures": 0, "open_count": 0, "closed_at": now})
        shared.delete("cbprobe:" + name)
        try:
            from . import services

            services.log_audit(None, "ops_circuit_closed", f"{name} circuit CLOSED (a request succeeded)",
                               {"action": "circuit", "integration": name}, "ops", name)
        except Exception:  # noqa: BLE001
            logger.warning("could not audit circuit closing")
    elif row.get("failures", 0):
        shared.write("cb:" + name, {"state": "closed", "failures": 0, "open_count": 0})


def reset(name, user=None):
    """Admin action: close the breaker now (the next failures start counting from zero)."""
    shared.write("cb:" + name, {"state": "closed", "failures": 0, "open_count": 0, "reset_at": time.time()})
    shared.delete("cbprobe:" + name)
    try:
        from . import services

        services.log_audit(user, "ops_circuit_closed", f"{name} circuit reset by an admin", {"action": "circuit", "integration": name}, "ops", name)
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- retry budget (shared across instances)
def retry_allowed(name):
    """Consume one retry token. First attempts are never budgeted - only retries of failed work."""
    if not config.get("OPS_RETRY_BUDGET_ENABLED") or actions.kill_switch_on():
        return True
    n = shared.incr_window("rb:" + name, 60)
    return n == 0 or n <= int(config.get("OPS_RETRY_BUDGET_PER_MINUTE"))


# ---------------------------------------------------------------- latency (per process)
_lock = threading.Lock()
_latency = {}


def record_latency(name, seconds):
    with _lock:
        _latency.setdefault(name, collections.deque(maxlen=200)).append(float(seconds))


def latency_p95(name):
    with _lock:
        values = sorted(_latency.get(name, ()))
    return values[min(len(values) - 1, int(0.95 * len(values)))] if len(values) >= 5 else None


def reset_latency():
    with _lock:
        _latency.clear()


def status(now=None):
    """Per-integration state for the dashboard and the analyzer."""
    now = time.time() if now is None else now
    out = {}
    for name in KNOWN:
        row = _row(name)
        is_open = row.get("state") == "open"
        out[name] = {"state": "open" if is_open else "closed", "failures": row.get("failures", 0),
                     "open_count": row.get("open_count", 0), "last_error": row.get("last_error", ""),
                     "open_for_s": max(0.0, now - row.get("opened", now)) if is_open else 0.0,
                     "retry_in_s": max(0.0, row.get("until", now) - now) if is_open else 0.0,
                     "p95_s": latency_p95(name)}
    return out
