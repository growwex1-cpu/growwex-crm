"""
Small, fail-safe wrapper around Django's cache framework.

Design rules
------------
* Uses whatever CACHES["default"] is configured (LocMemCache out of the box - no Redis, no paid
  service). LocMemCache is PER PROCESS: with several gunicorn workers each worker has its own copy.
  That is why only low-risk data is cached here and always with a SHORT time-to-live.
* NEVER cached: authorization decisions, permissions, lead/contact rows, lead statuses, assignments,
  attendance state, anything returned by access.visible_*().
* Cached: filter-dropdown option lists (lead source / import batch names) and the two heavy admin
  analytics aggregates. Keys always include the user (or "admin" for admin-only pages) and every
  query parameter that influences the result, so one person's data can never be served to another.
* A cache outage must not break a page: every operation is wrapped, and on any error the value is simply
  computed fresh.
* ``bump(namespace)`` changes a namespace "generation" so every key built from it stops matching at
  once (cheap invalidation without deleting keys one by one). With the default LocMemCache it only
  affects THIS process (other workers fall back on the TTL). Set REDIS_URL and the cache becomes shared:
  one bump (an atomic INCR) then invalidates every worker at once. Redis is optional; nothing else changes.
"""
import hashlib
import logging
import threading

from django.core.cache import cache

logger = logging.getLogger("crm")

NAMESPACE_TTL = 24 * 3600


def _org():
    """Every key carries the organisation, so two organisations can never read each other's cached values (0 = no context)."""
    from tenancy.context import get_current_org_id

    return get_current_org_id() or 0


def _generation(namespace):
    try:
        gen = cache.get(f"crm:o{_org()}:gen:{namespace}")
        if gen is None:
            gen = 1
            cache.set(f"crm:o{_org()}:gen:{namespace}", gen, NAMESPACE_TTL)
        return gen
    except Exception:  # noqa: BLE001 - cache down: behave as "no cache"
        return 0


def bump(namespace):
    """Invalidate every cached value of a namespace (all workers with Redis; this process with LocMem)."""
    key = f"crm:o{_org()}:gen:{namespace}"
    try:
        try:
            cache.incr(key)                    # atomic on Redis: two workers bumping together never lose an increment
        except ValueError:                     # key missing / backend without incr support
            cache.set(key, _generation(namespace) + 1, NAMESPACE_TTL)
    except Exception:  # noqa: BLE001
        logger.debug("cache bump failed for %s", namespace, exc_info=True)


def make_key(namespace, *parts):
    raw = "|".join(str(p) for p in parts)
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()
    return f"crm:o{_org()}:{namespace}:{_generation(namespace)}:{digest}"


def _ttl_multiplier():
    try:
        from .ops import actions

        return max(1, int(actions.ttl_multiplier()))
    except Exception:  # noqa: BLE001 - never let diagnostics break caching
        return 1


STATS = {}   # namespace -> [hits, misses]; plain counters, approximate under threads, bounded by the namespace count


def _count(namespace, hit):
    try:
        STATS.setdefault(namespace, [0, 0])[0 if hit else 1] += 1
    except Exception:  # noqa: BLE001
        pass


def stats():
    out = {}
    for ns, (hits, misses) in list(STATS.items()):
        total = hits + misses
        out[ns] = {"hits": hits, "misses": misses, "hit_rate": round(hits / total, 3) if total else 0.0}
    return out


def reset_stats():
    STATS.clear()


_inflight_lock = threading.Lock()
_inflight = {}   # key -> Lock; only keys being computed RIGHT NOW (bounded by concurrency, entries removed when done)


def cached(namespace, parts, ttl, producer):
    """Return the cached value for (namespace, parts) or compute it with producer() and store it for ttl seconds.

    Stampede protection (per process): when several threads miss the same key together, one computes and the others
    wait and then read the stored value, instead of all hitting the database. Cache errors fall back to computing."""
    key = make_key(namespace, *parts)
    try:
        hit = cache.get(key)
        if hit is not None:
            _count(namespace, True)
            return hit
    except Exception:  # noqa: BLE001
        _count(namespace, False)
        return producer()
    with _inflight_lock:
        lock = _inflight.setdefault(key, threading.Lock())
    try:
        with lock:
            try:
                hit = cache.get(key)           # someone else may have just filled it
                if hit is not None:
                    _count(namespace, True)
                    return hit
            except Exception:  # noqa: BLE001
                pass
            _count(namespace, False)
            value = producer()
            if namespace in REPORT_NAMESPACES:
                ttl = ttl * _ttl_multiplier()   # >1 only while the audited "extend_report_cache" mitigation is active
            try:
                cache.set(key, value, ttl)
            except Exception:  # noqa: BLE001 - unpicklable / backend error: just don't cache
                logger.debug("cache set failed for %s", namespace, exc_info=True)
            return value
    finally:
        with _inflight_lock:
            _inflight.pop(key, None)


# Namespaces that depend on lead / contact / assignment / document data.
REPORT_NAMESPACES = ("analytics_perf", "analytics_docs", "bi_reports")


def invalidate_reports():
    """Called whenever underlying data changes (model signals, finished bulk jobs and imports)."""
    for ns in REPORT_NAMESPACES:
        bump(ns)
