"""DB-backed fixed-window limiter, shared by every web instance. Keys are hashes of (scope, device): no phone numbers."""
import hashlib

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from crm.models import SmartCallRateBucket

DEFAULT_LIMITS = {          # scope: (max requests, window seconds)
    "lookup": (90, 60),     # caller-ID / follow-up lookups: one per call, but a busy telecaller can ring often
    "events": (120, 60),
    "consent": (20, 60),
    "status": (120, 60),
    "upload": (20, 60),
    "transcript": (30, 60),
}


def limits_for(scope):
    over = getattr(settings, "SMARTCALL_RATE_LIMITS", None) or {}
    return over.get(scope) or DEFAULT_LIMITS.get(scope) or (60, 60)


def hit(device_id, scope, now=None):
    """Count one request. Returns (allowed, retry_after_seconds)."""
    limit, window = limits_for(scope)
    now = now or timezone.now()
    key = hashlib.sha256(f"{scope}|{device_id}".encode()).hexdigest()[:64]
    with transaction.atomic():
        bucket = SmartCallRateBucket.objects.select_for_update().filter(key=key).first()
        if bucket is None:
            SmartCallRateBucket.objects.get_or_create(key=key, defaults={"window_start": now, "count": 0})
            bucket = SmartCallRateBucket.objects.select_for_update().get(key=key)
        elapsed = (now - bucket.window_start).total_seconds()
        if elapsed >= window:
            SmartCallRateBucket.objects.filter(pk=bucket.pk).update(window_start=now, count=1)
            return True, 0
        SmartCallRateBucket.objects.filter(pk=bucket.pk).update(count=F("count") + 1)
        count = bucket.count + 1
    if count > limit:
        return False, max(1, int(window - elapsed))
    return True, 0


def purge_old(older_than_hours=24):
    cutoff = timezone.now() - timezone.timedelta(hours=older_than_hours)
    return SmartCallRateBucket.objects.filter(window_start__lt=cutoff).delete()[0]
