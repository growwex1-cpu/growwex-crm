"""Request-time enforcement for Platform Owners: MFA gate, idle + absolute session limits, step-up (re-authentication).

Order in MIDDLEWARE: after TenantContextMiddleware (so request.is_platform_owner exists). Because it wraps EVERY request,
there is no URL (platform console, Django admin, workspace pages, JSON/XHR calls, old bookmarks) a half-authenticated or stale
owner session can reach. Non-session traffic (API keys, signed webhooks) never has an authenticated owner and is unaffected.
"""
from functools import wraps
from urllib.parse import urlsplit

from django.contrib import messages
from django.contrib.auth import logout
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect

from . import factors, mfa, security
from .audit import platform_audit

# Reachable while the MFA gate is still closed (everything else is refused).
GATE_OPEN_NAMES = tuple(f"{ns}:{n}" for ns in ("platform", "account") for n in (
    "mfa_challenge", "mfa_enrol", "mfa_logout", "mfa_recovery_codes", "passkey_register_options", "passkey_register_verify",
    "passkey_auth_options", "passkey_auth_verify")) + ("logout",)
STATIC_PREFIXES = ("/static/", "/healthz", "/favicon", "/robots.txt")


def _wants_json(request):
    return (request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in request.headers.get("accept", "")
            or request.path.startswith("/api/"))


def _deny(request, code, message, target):
    if _wants_json(request) or request.method not in ("GET", "HEAD"):
        if _wants_json(request):
            return JsonResponse({"error": code, "detail": message}, status=403)
        messages.warning(request, message)
    nxt = request.get_full_path() if request.method in ("GET", "HEAD") else ""
    return redirect(target + (f"?next={nxt}" if nxt else ""))


def _end_session(request, reason):
    platform_audit(request, reason, detail=f"owner session ended ({reason})")
    logout(request)


class OwnerSecurityMiddleware:
    """Second-factor gate and remote sign-out for every account; idle/absolute limits for Platform Owners."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated or request.path.startswith(STATIC_PREFIXES):
            return self.get_response(request)
        alive, enrolled = factors.track_session(request)
        if not alive:
            logout(request)
            return self._expired(request, "This session was signed out from another device.")
        owner = getattr(request, "is_platform_owner", False)
        now, sess, last = security.now(), request.session, None
        if owner:
            pol = security.policy()
            started, last = sess.get(security.SESSION_STARTED), sess.get(security.SESSION_LAST_SEEN)
            if started is None:                                # first request of this authenticated session
                started = sess[security.SESSION_STARTED] = now
            if now - started > pol.max_seconds:
                _end_session(request, "owner_session_expired_absolute")
                return self._expired(request, "Your session reached its maximum length. Please sign in again.")
            if last is not None and now - last > pol.idle_seconds:
                _end_session(request, "owner_session_expired_idle")
                return self._expired(request, "You were signed out after a period of inactivity. Please sign in again.")

        if (enrolled or factors.mfa_required(request)) and not (enrolled and factors.session_verified(request)):
            if not self._gate_open(request):
                if enrolled:
                    return _deny(request, "mfa_required", "Please complete the second verification step to continue.", factors.url_for(request, "mfa_challenge"))
                return _deny(request, "mfa_enrolment_required", "Set up two-step verification to continue.", factors.url_for(request, "mfa_enrol"))
        elif sess.get(factors.SESSION_CODES_PENDING) and not self._gate_open(request):
            return _deny(request, "recovery_codes_unconfirmed", "Please confirm that you saved your recovery codes.", factors.url_for(request, "mfa_recovery_codes"))

        if owner and (last is None or now - last >= security.TOUCH_EVERY):
            sess[security.SESSION_LAST_SEEN] = now
        return self.get_response(request)

    @staticmethod
    def _gate_open(request):
        from django.urls import resolve, Resolver404
        try:
            match = resolve(request.path_info)
        except Resolver404:
            return False
        return f"{match.namespace}:{match.url_name}" in GATE_OPEN_NAMES if match.namespace else match.url_name in GATE_OPEN_NAMES

    @staticmethod
    def _expired(request, message):
        if _wants_json(request):
            return JsonResponse({"error": "session_expired", "detail": message}, status=401)
        from django.conf import settings
        messages.info(request, message)
        return redirect(settings.LOGIN_URL)


def reauth_required(view=None, *, methods=("POST",)):
    """Step-up for sensitive actions: the owner must have confirmed password + authenticator within the policy window.
    Applies to the listed HTTP methods; the redirect carries ?next= so the owner returns to the page (the form is re-submitted)."""
    def deco(fn):
        @wraps(fn)
        def wrapped(request, *a, **kw):
            # Owners: always. Others: only when a second factor applies to them (otherwise there is nothing to step up with).
            applies = getattr(request, "is_platform_owner", False) or factors.has_factor(request.user) or factors.mfa_required(request)
            if request.method in methods and applies and not security.reauth_fresh(request):
                platform_audit(request, "reauth_required", detail=f"{request.method} {request.path} blocked until re-authentication")
                if _wants_json(request):
                    return JsonResponse({"error": "reauth_required"}, status=403)
                messages.warning(request, "For your security, please confirm it's you, then repeat the action.")
                back = request.path
                ref = urlsplit(request.headers.get("referer", ""))
                if request.method == "POST" and ref.netloc == request.get_host() and ref.path.startswith("/"):
                    back = ref.path
                return redirect(f"{factors.url_for(request, 'reauth')}?next={back}")
            return fn(request, *a, **kw)
        return wrapped
    return deco(view) if view else deco
