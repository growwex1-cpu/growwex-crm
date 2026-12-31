"""Per-organisation Lead ID prefix. Lead IDs stay derived from the global primary key (``KM-1058``), so existing IDs, Google
Sheet rows and n8n matching never change; only the prefix comes from the owning organisation (Growwex = KM)."""
import time

_cache = {}          # org_id -> (prefix, expires_at); a short TTL so another worker process can never keep a stale prefix for long
TTL = 300
DEFAULT = "KM"


def lead_prefix(org_id):
    if org_id is None:
        return DEFAULT
    hit = _cache.get(org_id)
    if hit is None or hit[1] < time.monotonic():
        from .models import Organization
        value = Organization.objects.filter(pk=org_id).values_list("lead_prefix", flat=True).first() or DEFAULT
        hit = _cache[org_id] = (value, time.monotonic() + TTL)
    return hit[0]


def invalidate(org_id=None):
    if org_id is None:
        _cache.clear()
    else:
        _cache.pop(org_id, None)
