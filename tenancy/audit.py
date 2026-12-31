from .models import PlatformAuditLog


def client_ip(request):
    if request is None:
        return None
    import ipaddress
    from .throttle import client_ip as trusted_ip      # honours AUTH_THROTTLE_TRUSTED_PROXIES; late import avoids a cycle
    try:
        return str(ipaddress.ip_address(trusted_ip(request)))   # the column is an IP-address type: anything else must be stored as NULL
    except ValueError:
        return None


def platform_audit(request_or_user, action, organization=None, detail=""):
    """Append-only record of a platform-level action. Never raises into the caller's flow."""
    request = request_or_user if hasattr(request_or_user, "META") else None
    user = getattr(request, "user", request_or_user)
    try:
        from django.db import transaction
        with transaction.atomic():           # own savepoint: a failed audit write can never abort the caller's transaction (PostgreSQL)
            return PlatformAuditLog.objects.create(
                actor=user if getattr(user, "pk", None) else None, action=action, organization=organization,
                detail=str(detail)[:2000], ip=client_ip(request))
    except Exception:  # pragma: no cover - auditing must not take the request down, but is loud in logs
        import logging
        logging.getLogger("tenancy").exception("platform audit write failed: %s", action)
        return None
