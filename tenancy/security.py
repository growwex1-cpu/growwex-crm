"""Platform Owner session policy and shared helpers.

Policy sources, strongest first: (1) a value saved in Platform settings, clamped to a safe range; (2) the environment variable;
(3) the built-in default. MFA being REQUIRED is environment-only (PLATFORM_OWNER_MFA_REQUIRED), so it cannot be weakened from
inside the app by a hijacked session.
"""
import time
from dataclasses import dataclass

from django.conf import settings

SESSION_STARTED = "gwx.owner.started"       # epoch seconds when this authenticated session began
SESSION_LAST_SEEN = "gwx.owner.last_seen"
SESSION_MFA = "gwx.owner.mfa"               # {"uid": user pk, "gen": MFA generation, "at": epoch}
SESSION_REAUTH_AT = "gwx.owner.reauth_at"
SESSION_NEW_CODES = "gwx.owner.new_codes"   # recovery codes shown exactly once, then removed
TOUCH_EVERY = 30                            # write the last-seen stamp at most every 30 s (avoids a session write per request)

RANGES = {"idle_minutes": (5, 120), "max_hours": (1, 24), "reauth_minutes": (1, 60)}


@dataclass(frozen=True)
class Policy:
    idle_seconds: int
    max_seconds: int
    reauth_seconds: int
    mfa_required: bool


def _clamped(raw, key, default):
    lo, hi = RANGES[key]
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        value = float(default)
    return max(lo, min(hi, value))


def policy():
    from .models import PlatformSetting
    rows = dict(PlatformSetting.objects.filter(key__in=("owner_idle_timeout_minutes", "owner_session_max_hours", "owner_reauth_minutes"))
                .values_list("key", "value"))
    idle = _clamped(rows.get("owner_idle_timeout_minutes") or getattr(settings, "PLATFORM_OWNER_IDLE_TIMEOUT_MINUTES", 30), "idle_minutes", 30)
    hours = _clamped(rows.get("owner_session_max_hours") or getattr(settings, "PLATFORM_OWNER_SESSION_MAX_HOURS", 8), "max_hours", 8)
    reauth = _clamped(rows.get("owner_reauth_minutes") or getattr(settings, "PLATFORM_OWNER_REAUTH_MINUTES", 10), "reauth_minutes", 10)
    return Policy(int(idle * 60), int(hours * 3600), int(reauth * 60), bool(getattr(settings, "PLATFORM_OWNER_MFA_REQUIRED", True)))


def now():
    return time.time()


def mark_mfa_verified(request, mfa):
    """Called after a successful TOTP / recovery-code check: rotate the session key (fixation defence) and stamp the session."""
    request.session.cycle_key()
    t = now()
    request.session[SESSION_MFA] = {"uid": request.user.pk, "gen": mfa.generation, "at": t}
    request.session[SESSION_REAUTH_AT] = t
    request.session.setdefault(SESSION_STARTED, t)
    request.session[SESSION_LAST_SEEN] = t


def mfa_session_ok(request, mfa):
    data = request.session.get(SESSION_MFA)
    return bool(mfa and mfa.is_enabled and isinstance(data, dict) and data.get("uid") == request.user.pk and data.get("gen") == mfa.generation)


def reauth_fresh(request, pol=None):
    pol = pol or policy()
    at = request.session.get(SESSION_REAUTH_AT)
    return isinstance(at, (int, float)) and (now() - at) <= pol.reauth_seconds


def destroy_user_sessions(user_pk):
    """Delete every server-side session belonging to this user (used by the administrative MFA reset)."""
    from django.contrib.sessions.models import Session
    from django.utils import timezone
    n = 0
    for s in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        try:
            if str(s.get_decoded().get("_auth_user_id")) == str(user_pk):
                s.delete()
                n += 1
        except Exception:     # undecodable / foreign session: not ours to judge
            continue
    return n
