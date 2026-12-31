"""Who needs a second factor, whether this session has proved one, and signed-in session records."""
import secrets
from datetime import timedelta

from django.conf import settings
from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils import timezone

from . import mfa, security
from .audit import client_ip
from .models import OrganizationMembership, PlatformOwnerMFA, UserSession, WebAuthnCredential

SESSION_SID = "gwx.sid"
SESSION_CODES_PENDING = "gwx.mfa.codes_pending"


def url_for(request, name):
    """Owners keep the existing /platform/security/ URLs; everyone else uses /account/security/."""
    ns = "platform" if getattr(request, "is_platform_owner", False) else "account"
    return reverse(f"{ns}:{name}")


def is_admin(user):
    if user.is_superuser or OrganizationMembership.objects.filter(user=user, is_active=True, org_role="admin").exists():
        return True
    try:
        return bool(user.staff_profile.is_admin)
    except Exception:       # no profile / no organisation context
        return False


def mfa_required(request):
    if getattr(request, "is_platform_owner", False):
        return security.policy().mfa_required
    if getattr(settings, "STAFF_MFA_REQUIRED", False):
        return True
    return getattr(settings, "ORG_ADMIN_MFA_REQUIRED", True) and is_admin(request.user)


def passkeys_of(user):
    return WebAuthnCredential.objects.filter(user=user, revoked_at__isnull=True)


def has_factor(user):
    return mfa.is_enrolled(user) or passkeys_of(user).exists()


def session_verified(request):
    data = request.session.get(security.SESSION_MFA)
    if not isinstance(data, dict) or data.get("uid") != request.user.pk:
        return False
    if data.get("method") == "passkey":
        return passkeys_of(request.user).filter(pk=data.get("cred")).exists()     # revocation ends the proof at once
    row = mfa.get_mfa(request.user)
    if row and row.is_enabled:
        return data.get("gen") == row.generation
    return data.get("method") == "recovery" and data.get("gen") == 0 and has_factor(request.user)


def mark_verified(request, method, credential=None):
    """Rotate the session key and stamp the proof. method: totp | recovery | passkey."""
    request.session.cycle_key()
    row, t = mfa.get_mfa(request.user), security.now()
    request.session[security.SESSION_MFA] = {"uid": request.user.pk, "gen": row.generation if row and row.is_enabled else 0,
                                             "method": method, "cred": getattr(credential, "pk", None), "at": t}
    request.session[security.SESSION_REAUTH_AT] = t
    request.session.setdefault(security.SESSION_STARTED, t)
    request.session[security.SESSION_LAST_SEEN] = t


# --- signed-in sessions ----------------------------------------------------------------------------------------------
def start_session(request, user):
    """Create the record at sign-in, so ordinary requests only read it."""
    sid = request.session[SESSION_SID] = secrets.token_urlsafe(32)
    return UserSession.objects.create(user=user, sid=sid, ip=client_ip(request), user_agent=request.headers.get("user-agent", "")[:200])


def track_session(request):
    """ONE query per request: (session still valid, account has a second factor)."""
    sid = request.session.get(SESSION_SID, "")
    row = (UserSession.objects.filter(sid=sid, user=request.user)
           .annotate(totp=Exists(PlatformOwnerMFA.objects.filter(user=OuterRef("user"), is_enabled=True)),
                     passkey=Exists(WebAuthnCredential.objects.filter(user=OuterRef("user"), revoked_at__isnull=True)))
           .first()) if sid else None
    if row is None:                          # a session from before this release, or a deleted record
        start_session(request, request.user)
        return True, has_factor(request.user)
    if row.revoked_at:
        return False, False
    if timezone.now() - row.last_seen_at > timedelta(seconds=60):
        UserSession.objects.filter(pk=row.pk).update(last_seen_at=timezone.now())
    return True, row.totp or row.passkey


def live_sessions(user):
    since = timezone.now() - timedelta(seconds=settings.SESSION_COOKIE_AGE)
    return UserSession.objects.filter(user=user, revoked_at__isnull=True, last_seen_at__gte=since).order_by("-last_seen_at")


def revoke_other_sessions(request):
    return live_sessions(request.user).exclude(sid=request.session.get(SESSION_SID, "")).update(revoked_at=timezone.now())
