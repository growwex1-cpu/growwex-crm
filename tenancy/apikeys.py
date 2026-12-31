"""Organisation resolution for token / key authenticated surfaces (n8n pull/ack, leads API, Android device APIs).

The organisation is derived ONLY from the credential:
  * X-N8N-API-KEY  -> OrganizationApiKey (sha256 hash lookup, unrevoked, organisation usable), or the legacy single
                      ``settings.N8N_API_KEY`` which maps to the Growwex organisation (so live n8n workflows keep working);
  * device Bearer  -> CallDevice.organization.
A payload field, header or URL naming an organisation is never consulted.
"""
import hashlib
import hmac
import secrets
from functools import wraps

from django.db.models import Q
from django.utils import timezone

from django.conf import settings
from django.http import JsonResponse
from django.utils import timezone

from .context import organization_context, platform_scope


KEY_PREFIX = "gwx_"


def hash_key(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def issue_key(org, purpose="leads"):
    """Create a key for ``org``. The raw value is returned ONCE and never stored (only its hash)."""
    from .models import OrganizationApiKey

    raw = KEY_PREFIX + secrets.token_urlsafe(32)
    with platform_scope():
        OrganizationApiKey.objects.create(organization=org, purpose=purpose, key_hash=hash_key(raw), prefix=raw[:8])
    return raw


def revoke_keys(org, purpose=None):
    from .models import OrganizationApiKey

    qs = OrganizationApiKey.objects.filter(organization=org, revoked_at__isnull=True)
    if purpose:
        qs = qs.filter(purpose=purpose)
    return qs.update(revoked_at=timezone.now())


def _legacy_org():
    from .models import Organization
    return Organization.objects.filter(slug="growwex").first()


def org_from_api_key(request):
    from .models import Organization, OrganizationApiKey

    provided = request.headers.get("X-N8N-API-KEY", "")
    if not provided:
        return None
    with platform_scope():
        if provided.startswith(KEY_PREFIX):          # per-organisation key: hash lookup (no DB work for anything else)
            row = (OrganizationApiKey.objects.select_related("organization")
                   .filter(key_hash=hash_key(provided), revoked_at__isnull=True).first())
            return row.organization if (row is not None and row.organization.is_usable) else None
        expected = getattr(settings, "N8N_API_KEY", "")
        if expected and legacy_key_enabled() and hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
            org = _legacy_org()
            if org is not None and org.is_usable:
                note_legacy_key_use(request)
                return org
    return None


def legacy_key_enabled():
    """N8N_LEGACY_KEY_ENABLED (default 1 = still accepted: nothing changes until the OWNER decides, after cutover, to set it to 0).
    This code never flips it and never revokes the production key."""
    return str(getattr(settings, "N8N_LEGACY_KEY_ENABLED", "1")).strip().lower() in ("1", "true", "yes", "on")


def note_legacy_key_use(request):
    """Record that the shared legacy key was just used (at most once every 5 minutes) so the owner can SEE when every workflow
    has moved to its organisation key. Stores only a timestamp and the request path: never the key."""
    import logging
    from django.core.cache import cache
    if not cache.add("gwx:legacy-key-noted", 1, 300):
        return
    from .models import PlatformSetting
    now = timezone.now().isoformat(timespec="seconds")
    PlatformSetting.objects.update_or_create(key="legacy_n8n_key_last_used", defaults={"value": now})
    logging.getLogger("tenancy.apikeys").warning("legacy shared N8N_API_KEY used on %s; migrate this caller to an organisation key", request.path)


def _json_401(message):
    return JsonResponse({"success": False, "message": message}, status=401)


def api_key_org(view):
    """Run an n8n-key view inside the key's organisation. 401 when the key is missing/invalid/unusable."""
    @wraps(view)
    def wrapped(request, *a, **kw):
        org = org_from_api_key(request)
        if org is None:
            return _json_401("Invalid or missing API key.")
        request.organization = org
        with organization_context(org):
            return view(request, *a, **kw)
    return wrapped


def device_org(view):
    """Run a device-token view inside the device's organisation (the view still authenticates the device itself)."""
    @wraps(view)
    def wrapped(request, *a, **kw):
        from crm.models import CallDevice, hash_token

        header = request.headers.get("Authorization", "")
        raw = header[7:].strip() if header.startswith("Bearer ") else ""
        org_id = None
        if raw:
            with platform_scope():
                hashed = hash_token(raw)          # the just-rotated token stays usable for its short grace period
                org_id = (CallDevice.all_orgs.filter(Q(token_hash=hashed) | Q(previous_token_hash=hashed, previous_valid_until__gt=timezone.now()),
                                                     is_active=True)
                          .values_list("organization_id", flat=True).first())
        if org_id is None:
            return _json_401("Invalid, revoked, or expired device token.")
        with organization_context(org_id):
            return view(request, *a, **kw)
    return wrapped
