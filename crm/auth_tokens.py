"""
Forgot-password / e-mail-verification service (Django side). E-mail itself is sent by n8n.

Flow
  1. request_password_reset(email, ip)  -> ALWAYS looks the same to the caller (no account enumeration).
  2. issue_token()                       -> raw token (256-bit, URL-safe); only its keyed hash is stored.
  3. dispatch()                          -> HMAC-signed POST to the n8n "auth e-mail" workflow, 2 attempts, short timeout.
  4. lookup()                            -> the e-mailed link is verified by hash, expiry, single use and account state.
  5. consume()                           -> marks the token used; every other open token of that account is voided.

Security properties (each has a test in crm/tests_password_reset.py and tests_standalone/test_security_tokens.py)
  * raw token never stored or logged; a database leak cannot be turned into working links
  * 30 minute expiry (settings.PASSWORD_RESET_TOKEN_MINUTES), single use, newest request voids older ones
  * only a VERIFIED e-mail on an ACTIVE account receives a reset link
  * per-e-mail and per-IP hourly limits, counted in the database (shared by every worker process)
  * identical response + (async) identical timing for known and unknown e-mails
"""
import hashlib
import json
import logging
import re
import threading
import time
from datetime import timedelta

import requests
from contextlib import nullcontext

from django.conf import settings
from django.contrib.auth.models import User
from django.db import close_old_connections, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from . import security_tokens as st, webhooks
from tenancy.context import get_current_org, organization_context, platform_scope
from tenancy.models import Organization, OrganizationMembership

from .models import AuthRequestLog, AuthToken, StaffProfile

log = logging.getLogger("crm.auth_email")

DISPATCH_ATTEMPTS = 2


def _pepper():
    return settings.SECRET_KEY


def _now():
    return timezone.now()


def email_hash(email):
    return hashlib.sha256(str(email or "").strip().lower().encode("utf-8")).hexdigest()


def _base_url(request=None):
    if settings.PUBLIC_BASE_URL:
        return settings.PUBLIC_BASE_URL
    return request.build_absolute_uri("/").rstrip("/") if request is not None else ""


def client_ip(request):
    # REMOTE_ADDR only. X-Forwarded-For is attacker-controlled unless a trusted proxy rewrites it; deployments behind
    # a proxy should configure that proxy (or Gunicorn --forwarded-allow-ips) so REMOTE_ADDR is the real client.
    if request is None:
        return None
    return (request.META.get("REMOTE_ADDR") or "")[:45] or None


# ------------------------------------------------------------------ rate limiting
def rate_limited(subject_hash, ip):
    since = _now() - timedelta(hours=1)
    per_email = AuthRequestLog.objects.filter(kind="password_reset", subject_hash=subject_hash, created_at__gte=since).count()
    if per_email >= settings.PASSWORD_RESET_MAX_PER_EMAIL_PER_HOUR:
        return True
    if ip:
        per_ip = AuthRequestLog.objects.filter(kind="password_reset", ip=ip, created_at__gte=since).count()
        if per_ip >= settings.PASSWORD_RESET_MAX_PER_IP_PER_HOUR:
            return True
    return False


def _record_request(subject_hash, ip):
    AuthRequestLog.objects.filter(created_at__lt=_now() - timedelta(days=2)).delete()
    AuthRequestLog.objects.create(kind="password_reset", subject_hash=subject_hash, ip=ip)


# ------------------------------------------------------------------ tokens
# Account recovery is used by people who are NOT signed in, so no organisation context exists yet. The organisation is
# derived on the server from the account (membership) or from the hashed token itself; never from request data.
def account_org(user):
    member = OrganizationMembership.objects.filter(user=user, is_active=True).select_related("organization").first()
    return member.organization if member else None


def token_org(raw):
    raw = str(raw or "")
    if not (20 <= len(raw) <= 100):
        return None
    with platform_scope():          # reads only which organisation owns this hashed token
        org_id = AuthToken.objects.filter(token_hash=st.hash_token(raw, _pepper())).values_list("organization_id", flat=True).first()
    return Organization.objects.filter(pk=org_id).first() if org_id else None


def in_account_org(user):
    org = account_org(user)
    return organization_context(org) if org else nullcontext()


def issue_token(user, purpose, email, created_by=None, ip=None):
    """Returns (AuthToken, raw_token). Older unused tokens of the same purpose for this user are voided."""
    raw = st.new_token()
    if purpose == AuthToken.PURPOSE_PASSWORD_RESET:
        lifetime = timedelta(minutes=settings.PASSWORD_RESET_TOKEN_MINUTES)
    else:
        lifetime = timedelta(hours=settings.EMAIL_VERIFY_TOKEN_HOURS)
    with in_account_org(user), transaction.atomic():
        AuthToken.objects.filter(user=user, purpose=purpose, used_at__isnull=True).update(used_at=_now())
        token = AuthToken.objects.create(
            user=user, purpose=purpose, email=email, token_hash=st.hash_token(raw, _pepper()),
            expires_at=_now() + lifetime, created_by=created_by if getattr(created_by, "pk", None) else None,
            requested_ip=ip)
    return token, raw


def lookup(raw, purpose):
    """The usable AuthToken for this raw value, else None. Unknown / expired / used / inactive account all look the same."""
    raw = str(raw or "")
    if not (20 <= len(raw) <= 100) or get_current_org() is None:       # unknown token: no organisation, same "invalid"
        return None
    candidate = AuthToken.objects.select_related("user").filter(
        token_hash=st.hash_token(raw, _pepper()), purpose=purpose).first()
    if candidate is None or not st.tokens_match(candidate.token_hash, st.hash_token(raw, _pepper())):
        return None
    if not candidate.is_usable or not candidate.user.is_active:
        return None
    profile = getattr(candidate.user, "staff_profile", None)
    if profile is not None and profile.status != StaffProfile.STATUS_ACTIVE:
        return None
    return candidate


def consume(token):
    """Atomically mark used. False if somebody else used it first (two tabs, double submit)."""
    won = AuthToken.objects.filter(pk=token.pk, used_at__isnull=True).update(used_at=_now())
    if won:
        AuthToken.objects.filter(user=token.user, purpose=token.purpose, used_at__isnull=True).update(used_at=_now())
    return bool(won)


# ------------------------------------------------------------------ n8n dispatch
def canonical_string(event, payload):
    """
    What is signed: the four fields that decide WHO gets WHICH link. n8n rebuilds this exact string from the parsed JSON
    (it cannot see the raw bytes), so both sides stay in step without depending on JSON formatting.
    """
    return "\n".join([event, str(payload.get("request_id", "")), str(payload.get("to_email", "")), str(payload.get("link", ""))])


def build_signed_request(event, payload):
    """(body_bytes, headers) for one signed POST to an auth e-mail workflow (also used by the Integrations test button)."""
    body = json.dumps({"event": event, **payload}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ts = int(time.time())
    headers = {"Content-Type": "application/json", "X-Growwex-Timestamp": str(ts)}
    if settings.N8N_WEBHOOK_KEY:
        headers["X-Growwex-Key"] = settings.N8N_WEBHOOK_KEY
    if settings.N8N_WEBHOOK_SECRET:
        headers["X-Growwex-Signature"] = st.sign_body(settings.N8N_WEBHOOK_SECRET, ts, canonical_string(event, payload))
    return body, headers


_SAFE_DETAIL = re.compile(r"[^A-Za-z0-9 .,_()'-]")      # no ':' or '/' so nothing URL-shaped can pass through
# What each answer from the n8n "Auth E-mail" workflow (its own validation code) means and what to change. Never contains a secret.
_N8N_HINTS = {
    "bad signature": "N8N_WEBHOOK_SECRET must equal SIGNING_SECRET inside the workflow's \"Validate & Build E-mail\" node",
    "workflow not configured": "set ALLOWED_LINK_PREFIX and SIGNING_SECRET inside the workflow's \"Validate & Build E-mail\" node",
    "link not allowed": "PUBLIC_BASE_URL must equal ALLOWED_LINK_PREFIX inside the workflow",
    "stale or missing timestamp": "the request timestamp was rejected (server clock) or the header was lost",
    "unknown event": "the workflow does not know this event: import the current Auth E-mail workflow export",
    "invalid recipient": "the e-mail address on the account is not valid",
    "missing request_id": "the request had no request_id",
}
_warned = set()


def _n8n_detail(resp):
    """The short 'error' string n8n's workflow answered with, reduced to safe characters ('' when there is none)."""
    try:
        data = resp.json()
    except Exception:  # noqa: BLE001 - not JSON (a proxy error page, a Header-Auth 403, ...)
        return ""
    err = data.get("error") if isinstance(data, dict) else None
    return _SAFE_DETAIL.sub("", err).strip()[:80] if isinstance(err, str) else ""


def _failure_reason(status, detail):
    """One admin-readable sentence for a non-2xx answer. No URL, no token, no secret."""
    if status in (401, 403) and not detail:
        return (f"HTTP {status}: n8n rejected the request before the workflow ran. N8N_WEBHOOK_KEY must equal the value of the n8n "
                "\"Header Auth\" credential (header X-Growwex-Key); n8n records no execution for such requests")
    if status == 404:
        return f"HTTP 404: the webhook was not found. Use the PRODUCTION URL of an ACTIVE workflow (not the test URL)"
    if detail:
        hint = _N8N_HINTS.get(detail)
        return f"HTTP {status}: workflow answered \"{detail}\"" + (f" - {hint}" if hint else "")
    return f"HTTP {status}"


def _warn_once(code, message):
    if code not in _warned:
        _warned.add(code)
        log.warning(message)


def _post_signed(event, payload):
    """
    One signed POST to the workflow that owns this e-mail event (webhooks.AUTH_EVENT_WORKFLOW): password reset /
    changed use the Password Reset Email webhook, verification uses the Staff Welcome Email webhook (which falls back to the same
    URL). NEVER the Lead Sync webhook. Disabled or unconfigured workflows get no request and a clear error.
    Returns (ok, error_text); never raises. Logs one safe line per attempt: event, workflow, source, host, status, reason
    (no e-mail address, no token, no URL path, no key or secret).
    """
    from urllib.parse import urlparse

    key = webhooks.AUTH_EVENT_WORKFLOW.get(event, webhooks.PASSWORD_RESET)
    resolved = webhooks.resolve(key)
    problem = resolved.problem()
    if problem:
        log.warning("auth e-mail event=%s workflow=%s NOT SENT: %s", event, key, problem)
        if resolved.enabled:   # "not configured" is a real fault; an admin switching a workflow off is not
            webhooks.record_result(key, False, error=problem)
        return False, problem
    url = resolved.url
    host = urlparse(url).hostname or "?"
    if not settings.N8N_WEBHOOK_KEY:
        _warn_once("no-key", "N8N_WEBHOOK_KEY is empty: requests carry no X-Growwex-Key header, so an n8n Header-Auth webhook rejects them "
                             "(HTTP 403) and records no execution.")
    if not settings.N8N_WEBHOOK_SECRET:
        _warn_once("no-secret", "N8N_WEBHOOK_SECRET is empty: requests are unsigned; the workflow answers \"bad signature\" unless REQUIRE_HMAC is off.")
    body, headers = build_signed_request(event, payload)
    last, status = "", None
    for attempt in range(DISPATCH_ATTEMPTS):
        try:
            resp = webhooks.http_post(url, data=body, headers=headers, timeout=settings.AUTH_EMAIL_TIMEOUT)
            status = resp.status_code
            if 200 <= resp.status_code < 300:
                log.info("auth e-mail event=%s workflow=%s source=%s host=%s result=ok status=%s", event, key, resolved.source, host, status)
                webhooks.record_result(key, True, http_status=status)
                return True, ""
            last = _failure_reason(resp.status_code, _n8n_detail(resp))
            if resp.status_code < 500 and resp.status_code != 429:
                break  # 4xx (bad key / bad payload): retrying cannot help
        except requests.exceptions.RequestException as exc:
            last, status = webhooks.describe_exception(exc, url), None
        if attempt + 1 < DISPATCH_ATTEMPTS:
            time.sleep(0.5)
    log.warning("auth e-mail event=%s workflow=%s source=%s host=%s result=FAILED status=%s reason=%s", event, key, resolved.source, host, status, last)
    webhooks.record_result(key, False, http_status=status, error=last, url=url)
    return False, last


def delivery_setup_summary():
    """What is missing for auth e-mails to be delivered, in plain words (variable NAMES only, never values). For the admin pages."""
    problems = []
    for key in (webhooks.PASSWORD_RESET, webhooks.STAFF_WELCOME):
        resolved = webhooks.resolve(key)
        if resolved.problem():
            problems.append(resolved.problem())
    if not settings.N8N_WEBHOOK_KEY:
        problems.append("N8N_WEBHOOK_KEY is not set on the server: n8n's Header-Auth webhook will reject every request and show no execution.")
    if not settings.N8N_WEBHOOK_SECRET:
        problems.append("N8N_WEBHOOK_SECRET is not set: requests are unsigned and the workflow answers \"bad signature\" (unless REQUIRE_HMAC is off).")
    if not settings.PUBLIC_BASE_URL:
        problems.append("PUBLIC_BASE_URL is not set: links use the address the admin is browsing from, which must equal the workflow's ALLOWED_LINK_PREFIX.")
    return {"problems": problems}


def dispatch(token, raw, request_base, purpose_event, extra=None):
    """Sends the e-mail through n8n and records the outcome on the token. Returns True on success."""
    user = token.user
    if token.purpose == AuthToken.PURPOSE_PASSWORD_RESET:
        path = reverse("password_reset_confirm", args=[raw])
        minutes = settings.PASSWORD_RESET_TOKEN_MINUTES
    else:
        path = reverse("email_verify", args=[raw])
        minutes = settings.EMAIL_VERIFY_TOKEN_HOURS * 60
    payload = {
        "to_email": token.email,
        "name": (user.get_full_name() or user.username),
        "link": f"{request_base}{path}",
        "expires_minutes": minutes,
        "request_id": f"auth-{token.pk}",
        "initiated_by_admin": bool(token.created_by_id),
    }
    payload.update(extra or {})
    ok, err = _post_signed(purpose_event, payload)
    token.delivery_attempts += 1
    token.delivery_status = AuthToken.DELIVERY_SENT if ok else AuthToken.DELIVERY_FAILED
    token.last_error = "" if ok else err[:500]
    token.delivered_at = _now() if ok else None
    token.save(update_fields=["delivery_attempts", "delivery_status", "last_error", "delivered_at"])
    if not ok:
        log.warning("auth e-mail %s not delivered (token %s): %s", purpose_event, token.pk, err)
    return ok


def notify_password_changed(user, request_base="", by_admin=False):
    """Best-effort 'your password was changed' e-mail (so an unexpected reset is noticed). Never raises."""
    if not user.email:
        return
    try:
        _post_signed("password_changed", {
            "to_email": user.email, "name": user.get_full_name() or user.username,
            "request_id": f"pwchg-{user.pk}-{int(time.time())}", "initiated_by_admin": bool(by_admin),
            "link": f"{request_base}{reverse('login')}", "expires_minutes": 0})
    except Exception:  # noqa: BLE001 - a notification must never break a password change
        log.exception("password_changed notification failed for user %s", user.pk)


def _run_async(fn, *args):
    if not settings.AUTH_EMAIL_ASYNC:
        fn(*args)
        return

    def _worker():
        try:
            fn(*args)
        except Exception:  # noqa: BLE001
            log.exception("async auth e-mail failed")
        finally:
            close_old_connections()

    from tenancy.context import start_thread

    start_thread(_worker)


# ------------------------------------------------------------------ public entry points
def eligibility(email):
    """(user, reason). reason is '' when a reset link may be sent, else one of: empty, no_account, ambiguous, inactive, not_verified."""
    email = str(email or "").strip()
    if not email:
        return None, "empty"
    users = list(User.objects.filter(Q(email__iexact=email), is_active=True)[:2])
    if not users:
        return None, "no_account"
    if len(users) != 1:
        return None, "ambiguous"        # never guess which account is meant
    user = users[0]
    profile = getattr(user, "staff_profile", None)
    if profile is not None:
        if profile.status != StaffProfile.STATUS_ACTIVE:
            return None, "inactive"
        if settings.PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL and not profile.email_verified:
            return None, "not_verified"
    elif settings.PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL:
        return None, "not_verified"
    return user, ""


def eligible_user(email):
    """The single active account that may receive a reset link for this address, else None."""
    return eligibility(email)[0]


def request_password_reset(email, request):
    """Handles one forgot-password submission. Returns nothing: the caller always shows the same page (no account enumeration)."""
    email = str(email or "").strip()
    ip = client_ip(request)
    subject = email_hash(email)
    limited = rate_limited(subject, ip)
    _record_request(subject, ip)
    if limited:
        log.info("password reset request ignored: reason=rate_limited")
        return
    user, reason = eligibility(email)
    if user is None:
        # Server-side only (the visitor always sees the same page). `not_verified` is the usual cause of "nothing reached n8n".
        log.info("password reset request ignored: reason=%s", reason)
        return
    if account_org(user) is None and get_current_org() is None:
        log.info("password reset request ignored: reason=no_organisation")
        return
    with in_account_org(user):
        token, raw = issue_token(user, AuthToken.PURPOSE_PASSWORD_RESET, user.email, ip=ip)
        base = _base_url(request)
        _run_async(dispatch, token, raw, base, "password_reset")      # the thread inherits this organisation


def send_admin_reset(target_user, admin_user, request):
    """An authorised admin sends a reset link to a staff member's e-mail. Returns (ok, message)."""
    profile = getattr(target_user, "staff_profile", None)
    if not target_user.email:
        return False, "This account has no e-mail address."
    if settings.PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL and not (profile and profile.email_verified):
        return False, "Verify this e-mail address first (send a verification e-mail, or mark it verified)."
    token, raw = issue_token(target_user, AuthToken.PURPOSE_PASSWORD_RESET, target_user.email,
                             created_by=admin_user, ip=client_ip(request))
    ok = dispatch(token, raw, _base_url(request), "password_reset")
    return ok, ("Password reset e-mail sent." if ok else
                "The e-mail could not be handed to the automation service: " + (token.last_error or "unknown reason") + ".")


def send_verification(target_user, admin_user, request):
    if not target_user.email:
        return False, "This account has no e-mail address."
    token, raw = issue_token(target_user, AuthToken.PURPOSE_VERIFY_EMAIL, target_user.email,
                             created_by=admin_user, ip=client_ip(request))
    ok = dispatch(token, raw, _base_url(request), "verify_email")
    return ok, ("Verification e-mail sent." if ok else
                "The e-mail could not be handed to the automation service: " + (token.last_error or "unknown reason") + ".")


def retry_failed(max_age_minutes=60):
    """
    Re-issues links whose hand-over to n8n failed (the raw token is not stored, so a NEW link is generated).
    Only for the most recent failed token of an account, and only if no later token was delivered. Returns count sent.
    """
    base = settings.PUBLIC_BASE_URL
    if not base:
        return 0          # no request is available here, so without a configured public URL a link would be unusable
    since = _now() - timedelta(minutes=max_age_minutes)
    sent = 0
    for failed in AuthToken.objects.filter(delivery_status=AuthToken.DELIVERY_FAILED, used_at__isnull=True,
                                           created_at__gte=since).select_related("user"):
        newer = AuthToken.objects.filter(user=failed.user, purpose=failed.purpose, created_at__gt=failed.created_at).exists()
        if newer or not failed.user.is_active or failed.delivery_attempts >= 4:
            continue
        token, raw = issue_token(failed.user, failed.purpose, failed.user.email, created_by=failed.created_by)
        token.delivery_attempts = failed.delivery_attempts
        event = "password_reset" if failed.purpose == AuthToken.PURPOSE_PASSWORD_RESET else "verify_email"
        if dispatch(token, raw, base, event):
            sent += 1
    return sent
