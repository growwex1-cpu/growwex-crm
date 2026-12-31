"""Brute-force / credential-stuffing protection for sign-in and the Platform Owner MFA challenge.

* Enforced INSIDE the authentication backend, so every route that calls authenticate() with a request (web login, Django admin
  login, any future form) is covered; there is no separate "alternate login" path to forget.
* Counters are DB-backed (shared by all instances). Identifiers are stored only as keyed hashes.
* Lockouts are PROGRESSIVE (each lock at a scope escalates one step) and ALWAYS TEMPORARY; the level decays after a quiet period.
* The user-facing message is identical whether or not the account exists. A locked identifier is not even password-checked.
* Different scopes: ordinary account, ordinary IP, account+IP pair, Platform Owner account, Platform Owner IP, MFA per owner, MFA per IP.
  The IP limits are deliberately generous so an office behind one NAT address is slowed, not shut out.
"""
import datetime as _dt
import hashlib
import hmac
import logging
from dataclasses import dataclass

from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import AuthThrottle

log = logging.getLogger("tenancy.throttle")


@dataclass(frozen=True)
class Rule:
    limit: int            # failures inside `window` that trigger a lock
    window: int           # seconds over which failures are counted
    steps: tuple          # lock duration (seconds) at escalation level 1, 2, 3 ...; the last step is the cap
    decay: int = 21600    # seconds of quiet after which the escalation level starts over (6 h)


DEFAULT_RULES = {
    "login:acct": Rule(8, 900, (60, 120, 300, 900)),            # any submitted username/e-mail, existing or not
    "login:pair": Rule(5, 900, (60, 300, 900)),                 # that username from that IP
    "login:ip": Rule(40, 900, (60, 300, 900, 1800)),            # one address trying many accounts (credential stuffing); generous for NAT
    "owner:acct": Rule(4, 900, (120, 600, 1800, 3600)),         # Platform Owner accounts: stricter, but still expiring
    "owner:ip": Rule(10, 900, (300, 900, 3600)),
    "mfa:user": Rule(5, 600, (60, 300, 900, 1800, 3600)),       # TOTP / recovery-code guesses per owner
    "mfa:ip": Rule(20, 600, (60, 300, 900, 1800)),
}


def rules():
    over = getattr(settings, "AUTH_THROTTLE_RULES", None) or {}
    return {k: over.get(k, v) for k, v in DEFAULT_RULES.items()}


def enabled():
    return bool(getattr(settings, "AUTH_THROTTLE_ENABLED", True))


def client_ip(request):
    """REMOTE_ADDR, or the right-most X-Forwarded-For entry beyond AUTH_THROTTLE_TRUSTED_PROXIES hops (0 = trust none, the default).
    Left-most entries are attacker-controlled; counting from the right is the only safe way behind a known number of proxies."""
    remote = request.META.get("REMOTE_ADDR", "") or "unknown"
    hops = int(getattr(settings, "AUTH_THROTTLE_TRUSTED_PROXIES", 0) or 0)
    if hops > 0:
        parts = [p.strip() for p in request.META.get("HTTP_X_FORWARDED_FOR", "").split(",") if p.strip()]
        if len(parts) >= hops:
            return parts[-hops][:45]
    return remote[:45]


def _h(value):
    key = (settings.SECRET_KEY + "|gwx-throttle").encode()
    return hmac.new(key, str(value).strip().lower().encode(), hashlib.sha256).hexdigest()


def _keys(request, identifier, owner):
    ip, ident = client_ip(request), (identifier or "").strip().lower()
    keys = [("login:ip", ip), ("login:acct", ident), ("login:pair", f"{ident}|{ip}")]
    if owner:
        keys += [("owner:acct", ident), ("owner:ip", ip)]
    return keys


def _is_owner_identifier(identifier):
    from django.contrib.auth import get_user_model
    from django.db.models import Q
    from .models import PlatformOwner
    ident = (identifier or "").strip()
    if not ident:
        return False
    U = get_user_model()
    return PlatformOwner.objects.filter(is_active=True).filter(
        Q(user__username__iexact=ident) | Q(user__email__iexact=ident)).exists()


def remaining(scope_keys):
    """Seconds left on the longest active lock among (scope, raw key) pairs; 0 when none."""
    if not enabled():
        return 0
    now = timezone.now()
    longest = 0
    for scope, raw in scope_keys:
        row = AuthThrottle.objects.filter(scope=scope, key_hash=_h(raw), locked_until__gt=now).first()
        if row:
            longest = max(longest, int((row.locked_until - now).total_seconds()) + 1)
    return longest


def _fail(scope, raw):
    """Count one failure; return the new lock length in seconds if this failure triggered a lock, else 0."""
    rule, now = rules()[scope], timezone.now()
    with transaction.atomic():
        row, _ = AuthThrottle.objects.select_for_update().get_or_create(scope=scope, key_hash=_h(raw))
        if row.locked_until and row.locked_until > now:
            return 0                                                      # already locked: do not escalate further while waiting
        if (now - row.window_started).total_seconds() > rule.window:
            row.fail_count, row.window_started = 0, now
        if row.lock_level and (now - row.updated_at).total_seconds() > rule.decay:
            row.lock_level = 0                                            # a long quiet period forgives earlier escalation
        row.fail_count += 1
        lock = 0
        if row.fail_count >= rule.limit:
            row.lock_level += 1
            lock = rule.steps[min(row.lock_level, len(rule.steps)) - 1]
            row.locked_until = now + _dt.timedelta(seconds=lock)
            row.fail_count, row.window_started = 0, now
        row.save()
        return lock


def _clear(scope, raw):
    AuthThrottle.objects.filter(scope=scope, key_hash=_h(raw)).update(fail_count=0, lock_level=0, locked_until=None)


# ------------------------------------------------------------------ sign-in
def check_login(request, identifier):
    """Seconds the caller must wait (0 = may try). Also remembered on the request for the form's message."""
    if not enabled():
        return 0
    wait = remaining(_keys(request, identifier, _is_owner_identifier(identifier)))
    request._auth_throttle_wait = wait
    return wait


def record_login_failure(request, identifier):
    if not enabled():
        return
    from .audit import platform_audit
    owner = _is_owner_identifier(identifier)
    for scope, raw in _keys(request, identifier, owner):
        lock = _fail(scope, raw)
        if lock:
            who = "an account" if scope.endswith("acct") or scope.endswith("pair") else "an address"
            platform_audit(request, "auth_lockout", detail=f"scope={scope} lock={lock}s ({who}; owner_account={owner})")
            if scope in ("login:ip", "owner:ip"):
                platform_audit(request, "credential_stuffing_suspected", detail=f"many failed sign-ins from one address; scope={scope}")
    if owner:
        platform_audit(request, "owner_login_failed", detail="failed Platform Owner password attempt")


def record_login_success(request, identifier):
    """Safe reset: this account's (and account+IP) counters restart. The IP counter is NOT cleared: one good login must not erase
    evidence of a credential-stuffing run from that address (it expires by itself with its window)."""
    ident = (identifier or "").strip().lower()
    for scope, raw in (("login:acct", ident), ("login:pair", f"{ident}|{client_ip(request)}"), ("owner:acct", ident)):
        _clear(scope, raw)


class ThrottledModelBackend(ModelBackend):
    """ModelBackend that refuses to even check a password while the identifier / address is locked."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if request is None or not enabled():        # non-HTTP callers (management commands, test Client.login) are not rate-limited
            return super().authenticate(request, username=username, password=password, **kwargs)
        ident = username if username is not None else kwargs.get("email") or ""
        if check_login(request, ident):
            request._auth_throttled = True          # tells the user_login_failed handler not to count a refused attempt
            raise PermissionDenied("throttled")
        user = super().authenticate(request, username=username, password=password, **kwargs)
        if user is not None:
            record_login_success(request, ident)
        return user


def on_login_failed(sender, credentials, request=None, **kwargs):
    if request is None or not enabled() or getattr(request, "_auth_throttled", False):
        return
    ident = credentials.get("username") or credentials.get("email") or ""
    record_login_failure(request, ident)
    request._auth_throttle_wait = remaining(_keys(request, ident, False))      # a failure that just triggered a lock says so at once


def lock_message(wait):
    minutes = max(1, (int(wait) + 59) // 60)
    return f"Too many sign-in attempts. Please wait about {minutes} minute{'s' if minutes != 1 else ''} and try again."


# ------------------------------------------------------------------ MFA challenge
def check_mfa(request, user):
    return remaining([("mfa:user", user.pk), ("mfa:ip", client_ip(request))]) if enabled() else 0


def record_mfa_failure(request, user):
    if not enabled():
        return 0
    from .audit import platform_audit
    longest = 0
    for scope, raw in (("mfa:user", user.pk), ("mfa:ip", client_ip(request))):
        lock = _fail(scope, raw)
        if lock:
            platform_audit(request, "mfa_locked", detail=f"scope={scope} lock={lock}s")
        longest = max(longest, lock)
    platform_audit(request, "mfa_failed", detail="incorrect authenticator or recovery code")
    return longest


def record_mfa_success(request, user):
    _clear("mfa:user", user.pk)


def purge_old(days=30):
    """Housekeeping for a scheduled job: drop counters untouched for a while."""
    return AuthThrottle.objects.filter(updated_at__lt=timezone.now() - _dt.timedelta(days=days)).delete()[0]
