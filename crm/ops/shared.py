"""
Shared, persistent coordination between Render instances - no new infrastructure and no migration.

State is kept in the existing `Setting` table (key/value, unique key) under the prefix "ops:". Every instance of the
application reads the same rows, so mitigation flags, cooldowns, circuit-breaker state, retry budgets and the kill
switch are consistent across instances and survive restarts. (An in-memory flag or the per-process cache would not.)

* Reads are memoised per process for OPS_SHARED_CACHE_SECONDS (default 5 s) so the hot request path costs at most one
  tiny query per few seconds; writes update the local memo immediately. Other instances see a change within that window.
* `add()` is an atomic claim (create-if-absent / compare-and-swap if expired): exactly one instance wins.
* Everything FAILS SAFE: a database error means "no state" (no mitigation, breaker closed), never an exception.
* Values are small JSON objects; a value may carry "until" (epoch seconds) after which `read()` treats it as absent.
"""
import json
import logging
import threading
import time

from . import config

logger = logging.getLogger("crm.ops")
PREFIX = "ops:"
_lock = threading.Lock()
_memo = {}          # name -> (fetched_at, value)


def _model():
    from ..models import Setting

    return Setting


def _key(name):
    return (PREFIX + name)[:80]


def reset_local():
    """Forget the per-process memo (tests; or after an admin action when an immediate re-read is wanted)."""
    with _lock:
        _memo.clear()


def _remember(name, value, now):
    if float(config.get("OPS_SHARED_CACHE_SECONDS")) > 0:
        with _lock:
            _memo[name] = (now, value)


def _parse(raw):
    try:
        value = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read(name, now=None, include_expired=False):
    """The stored dict, or None. Expired values (their "until" has passed) are None unless include_expired."""
    now = time.time() if now is None else now
    ttl = float(config.get("OPS_SHARED_CACHE_SECONDS"))
    value, hit = None, False
    if ttl > 0:
        with _lock:
            cached = _memo.get(name)
        if cached and now - cached[0] < ttl:
            value, hit = cached[1], True
    if not hit:
        try:
            raw = _model().objects.filter(key=_key(name)).values_list("value", flat=True).first()
            value = _parse(raw)
        except Exception:  # noqa: BLE001 - fail safe: no shared state
            logger.warning("shared state read failed (%s)", name)
            return None
        _remember(name, value, now)
    if value is not None and not include_expired and value.get("until") is not None and value["until"] <= now:
        return None
    return value


def write(name, value, now=None):
    now = time.time() if now is None else now
    try:
        _model().objects.update_or_create(key=_key(name), defaults={"value": json.dumps(value, default=str)})
    except Exception:  # noqa: BLE001
        logger.warning("shared state write failed (%s)", name)
        return False
    _remember(name, value, now)
    return True


def delete(name):
    try:
        _model().objects.filter(key=_key(name)).delete()
    except Exception:  # noqa: BLE001
        return False
    with _lock:
        _memo.pop(name, None)
    return True


def add(name, seconds, now=None):
    """Atomic claim: True for exactly one caller (across instances) until `seconds` have passed. Used for cooldowns,
    "only one instance runs the analysis" and "only one half-open probe"."""
    now = time.time() if now is None else now
    fresh = json.dumps({"until": now + seconds})
    try:
        Model, key = _model(), _key(name)     # inside the try: a broken/unavailable store must fail safe (False), never raise
        obj, created = Model.objects.get_or_create(key=key, defaults={"value": fresh})
        if created:
            _remember(name, {"until": now + seconds}, now)
            return True
        current = _parse(obj.value) or {}
        if current.get("until", 0) > now:
            return False
        won = Model.objects.filter(key=key, value=obj.value).update(value=fresh) == 1   # compare-and-swap
        if won:
            _remember(name, {"until": now + seconds}, now)
        return won
    except Exception:  # noqa: BLE001 - when in doubt do NOT claim (callers treat False as "someone else has it")
        logger.warning("shared claim failed (%s)", name)
        return False


def incr_window(name, window_seconds, now=None, amount=1):
    """Fixed-window counter shared by all instances; returns the count INCLUDING this increment (0 on error = allow).
    Increments use compare-and-swap with a few retries, so a burst can overshoot a limit slightly but never by much."""
    now = time.time() if now is None else now
    bucket = int(now // window_seconds)
    try:
        Model, key = _model(), _key(f"{name}:{bucket}")     # inside the try: an unavailable store means "allow" (0), never an exception
        for _ in range(4):
            obj, created = Model.objects.get_or_create(
                key=key, defaults={"value": json.dumps({"n": amount, "until": (bucket + 2) * window_seconds})})
            if created:
                Model.objects.filter(key__startswith=_key(name + ":")).exclude(key=key).filter(
                    key__lt=key).delete()                 # drop old windows of this counter (best effort)
                return amount
            cur = _parse(obj.value) or {"n": 0}
            new = json.dumps({"n": int(cur.get("n", 0)) + amount, "until": (bucket + 2) * window_seconds})
            if Model.objects.filter(key=key, value=obj.value).update(value=new) == 1:
                return int(cur.get("n", 0)) + amount
        return 0
    except Exception:  # noqa: BLE001
        logger.warning("shared counter failed (%s)", name)
        return 0
