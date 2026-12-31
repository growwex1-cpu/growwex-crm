"""Account security for every user: MFA, passkeys, re-authentication, recovery codes, devices and sessions.
Mounted twice: /platform/security/ (Platform Owners) and /account/security/ (everyone else)."""
import json
from django import forms
from django.contrib import messages
from django.contrib.auth import authenticate, logout
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import factors, mfa, passkeys, security, throttle
from .access import is_platform_owner
from .owner_security import reauth_required
from .audit import platform_audit
from .models import PlatformAuditLog, UserSession


def _signed_in(view):
    """Login required. The /platform/ copy of these pages stays owner-only."""
    @login_required
    @never_cache
    def wrapped(request, *a, **kw):
        if request.resolver_match.namespace == "platform" and not is_platform_owner(request.user):
            raise PermissionDenied("You do not have access to this page.")
        return view(request, *a, **kw)
    wrapped.__name__ = view.__name__
    return wrapped


def _urls(request):
    names = ("security", "mfa_challenge", "mfa_enrol", "mfa_recovery_codes", "mfa_regenerate", "mfa_disable", "mfa_logout", "reauth",
             "passkey_register_options", "passkey_register_verify", "passkey_auth_options", "passkey_auth_verify", "sessions_revoke_others")
    return {n: factors.url_for(request, n) for n in names}


def _home(request):
    return reverse("platform:overview") if is_platform_owner(request.user) else "/"


def _next(request, default=None, raw=None):
    nxt = raw or request.POST.get("next") or request.GET.get("next") or ""
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return nxt
    return default or _home(request)


def _locked(request):
    wait = throttle.check_mfa(request, request.user)
    if wait:
        platform_audit(request, "mfa_attempt_while_locked", detail=f"{wait}s remaining")
        messages.error(request, throttle.lock_message(wait))
    return wait


class CodeForm(forms.Form):
    code = forms.CharField(max_length=32, strip=True, widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric", "autofocus": True}))


class ConfirmForm(forms.Form):
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}), strip=False)
    code = forms.CharField(max_length=16, strip=True, widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}))


class EnrolForm(forms.Form):
    password = forms.CharField(widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}), strip=False)
    code = forms.CharField(max_length=16, strip=True, widget=forms.TextInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}))


def _password_ok(request, password):
    # authenticate() without the request: the password check here must not feed (or be blocked by) the sign-in counters; this
    # path has its own MFA-scope counters, and requires a session that already passed the sign-in throttle.
    return authenticate(username=request.user.get_username(), password=password) == request.user


@_signed_in
def challenge(request):
    if not factors.has_factor(request.user):
        return redirect(factors.url_for(request, "mfa_enrol"))
    if factors.session_verified(request):
        return redirect(_next(request))
    totp = mfa.is_enrolled(request.user)
    has_passkey = bool(passkeys.config()) and factors.passkeys_of(request.user).exists()
    use_recovery = request.POST.get("use_recovery") == "1" or request.GET.get("recovery") == "1"
    form = CodeForm(request.POST or None)
    # the code form shows when it is the only method, was chosen, or was just submitted
    show_code = totp and not use_recovery and (not has_passkey or request.GET.get("method") == "totp" or request.method == "POST")
    ctx = {"form": form, "use_recovery": use_recovery, "totp": totp, "has_passkey": has_passkey, "show_code": show_code, "u": _urls(request),
           "next": request.POST.get("next") or request.GET.get("next", "")}
    if request.method == "POST" and form.is_valid():
        if _locked(request):
            return render(request, "platform/mfa_challenge.html", ctx, status=429)
        code = form.cleaned_data["code"]
        how = "recovery" if use_recovery else "totp"
        ok = mfa.use_recovery_code(request.user, code) if use_recovery else mfa.verify_totp(request.user, code)
        if ok:
            throttle.record_mfa_success(request, request.user)
            factors.mark_verified(request, how)
            if use_recovery:
                left = mfa.remaining_recovery_codes(request.user)
                platform_audit(request, "mfa_recovery_code_used", detail=f"{left} recovery codes left")
                messages.warning(request, f"Recovery code accepted. {left} left: generate new ones soon.")
            else:
                platform_audit(request, "mfa_verified", detail="authenticator code accepted")
            return redirect(_next(request))
        lock = throttle.record_mfa_failure(request, request.user)
        platform_audit(request, "mfa_failed", detail="incorrect authenticator or recovery code")
        messages.error(request, throttle.lock_message(lock) if lock else "That code is not valid. Please try again.")
    return render(request, "platform/mfa_challenge.html", ctx)


def _may_add_factor(request):
    """CRITICAL: a password-only session must never add a factor to an account that already has one."""
    if not factors.has_factor(request.user):
        return None
    if not factors.session_verified(request):
        return "mfa_challenge"
    return None if security.reauth_fresh(request) else "reauth"


@_signed_in
def enrol(request):
    if mfa.is_enrolled(request.user):
        return redirect(factors.url_for(request, "security"))
    blocked = _may_add_factor(request)
    if blocked:
        return redirect(f"{factors.url_for(request, blocked)}?next={request.path}")
    row = mfa.begin_enrolment(request.user)
    secret = mfa.decrypt_secret(row.secret_enc)
    if secret is None:                      # pending secret under a key that is gone: nothing enrolled is lost
        row.delete()
        row = mfa.begin_enrolment(request.user)
        secret = mfa.decrypt_secret(row.secret_enc)
    form = EnrolForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if _locked(request):
            pass
        elif not _password_ok(request, form.cleaned_data["password"]):
            throttle.record_mfa_failure(request, request.user)
            messages.error(request, "Password or code is not correct.")
        else:
            codes = mfa.confirm_enrolment(request.user, form.cleaned_data["code"])
            if codes is not None:
                platform_audit(request, "mfa_enrolled", detail="authenticator app enrolled")
                factors.mark_verified(request, "totp")
                if not codes:
                    messages.success(request, "Authenticator app added. Your existing recovery codes still work.")
                    return redirect(factors.url_for(request, "security"))
                _show_codes(request, codes)
                return redirect(factors.url_for(request, "mfa_recovery_codes"))
            lock = throttle.record_mfa_failure(request, request.user)
            messages.error(request, throttle.lock_message(lock) if lock else "Password or code is not correct.")
    uri = mfa.provisioning_uri(request.user, secret)
    return render(request, "platform/mfa_enrol.html", {
        "form": form, "qr_svg": mfa.qr_svg(uri), "manual_key": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)),
        "u": _urls(request), "passkeys_on": bool(passkeys.config()), "first": not factors.has_factor(request.user)})


def _show_codes(request, codes):
    request.session[security.SESSION_NEW_CODES] = codes
    request.session[factors.SESSION_CODES_PENDING] = True


@_signed_in
def recovery_codes(request):
    """Codes are shown once. Access stays closed until the user confirms they saved them."""
    pending = request.session.get(factors.SESSION_CODES_PENDING)
    if pending and not factors.session_verified(request):
        return redirect(factors.url_for(request, "mfa_challenge"))
    if request.method == "POST" and pending:
        if request.POST.get("new") == "1" and security.reauth_fresh(request):
            _show_codes(request, mfa.regenerate_recovery_codes(request.user))
            return redirect(request.path)
        if request.POST.get("saved") == "1":
            request.session.pop(factors.SESSION_CODES_PENDING, None)
            request.session.pop(security.SESSION_NEW_CODES, None)
            platform_audit(request, "mfa_enrolment_completed", detail="recovery codes confirmed as saved")
            return redirect(_home(request))
        messages.error(request, "Tick the box once you have saved the codes.")
    codes = request.session.pop(security.SESSION_NEW_CODES, None)
    if not codes and not pending:
        return redirect(factors.url_for(request, "security"))
    return render(request, "platform/mfa_recovery_codes.html", {"codes": codes, "u": _urls(request)})


EVENTS = ("owner_login", "login_success", "login_failed", "owner_logout", "password_changed", "session_revoked", "reauth_ok",
          "mfa_", "passkey_")


@_signed_in
def security_home(request):
    user, pol = request.user, security.policy()
    from django.db.models import Q
    wanted = Q()
    for name in EVENTS:
        wanted |= Q(action__startswith=name)
    mine = PlatformAuditLog.objects.filter(wanted, actor=user)
    day = timezone.now() - timezone.timedelta(hours=24)
    return render(request, "account/security.html", {
        "base_template": "platform/base.html" if request.resolver_match.namespace == "platform" else "base.html",
        "enrolled": mfa.is_enrolled(user), "remaining": mfa.remaining_recovery_codes(user), "policy": pol,
        "required": factors.mfa_required(request), "passkeys": factors.passkeys_of(user).order_by("created_at"),
        "passkeys_on": bool(passkeys.config()), "sessions": factors.live_sessions(user),
        "current_sid": request.session.get(factors.SESSION_SID), "events": mine[:30],
        "failed_24h": mine.filter(action__in=("login_failed", "mfa_failed"), at__gte=day).count(),
        "recovery_24h": mine.filter(action="mfa_recovery_code_used", at__gte=day).count(),
        "idle_minutes": pol.idle_seconds // 60, "max_hours": pol.max_seconds // 3600, "reauth_minutes": pol.reauth_seconds // 60,
        "u": _urls(request), "pf_active": "security", "active_page": "account_security",
        "ns": request.resolver_match.namespace})


def _confirmed(request, form):
    """Password + a fresh authenticator code, counted against the MFA throttle."""
    if _locked(request):
        return False
    if form.is_valid() and _password_ok(request, form.cleaned_data["password"]) and mfa.verify_totp(request.user, form.cleaned_data["code"]):
        throttle.record_mfa_success(request, request.user)
        request.session[security.SESSION_REAUTH_AT] = security.now()
        return True
    lock = throttle.record_mfa_failure(request, request.user)
    messages.error(request, throttle.lock_message(lock) if lock else "Password or code is not correct.")
    return False


@_signed_in
@require_POST
def regenerate(request):
    passkey_fresh = factors.has_factor(request.user) and not mfa.is_enrolled(request.user) and security.reauth_fresh(request)
    if passkey_fresh or _confirmed(request, ConfirmForm(request.POST)):
        request.session[security.SESSION_NEW_CODES] = mfa.regenerate_recovery_codes(request.user)
        platform_audit(request, "mfa_recovery_regenerated", detail="old recovery codes invalidated, new set issued")
        return redirect(factors.url_for(request, "mfa_recovery_codes"))
    return redirect(factors.url_for(request, "security" if mfa.is_enrolled(request.user) else "reauth"))


@_signed_in
@require_POST
def disable(request):
    """Remove the authenticator app. Refused if a second factor is required and there is no passkey to take its place."""
    keeps_factor = factors.passkeys_of(request.user).exists()
    if factors.mfa_required(request) and not keeps_factor:
        messages.error(request, "Two-step verification is required for your account. Add a passkey first.")
        platform_audit(request, "mfa_disable_refused", detail="disable attempted while MFA is required")
    elif _confirmed(request, ConfirmForm(request.POST)):
        from .models import PlatformOwnerMFA
        PlatformOwnerMFA.objects.filter(user=request.user).delete()
        if not keeps_factor:
            mfa.disable(request.user)
        factors.revoke_other_sessions(request)
        platform_audit(request, "mfa_disabled", detail="authenticator app removed")
        messages.success(request, "Authenticator app removed.")
        if keeps_factor:            # this session's proof came from the removed app: verify again with the passkey
            return redirect(factors.url_for(request, "mfa_challenge"))
    return redirect(factors.url_for(request, "security"))


@_signed_in
def reauth(request):
    if factors.has_factor(request.user) and not factors.session_verified(request):
        return redirect(factors.url_for(request, "mfa_challenge"))
    form = ConfirmForm(request.POST or None)
    if request.method == "POST":
        if _confirmed(request, form):
            platform_audit(request, "reauth_ok", detail="step-up confirmation accepted")
            messages.success(request, "Confirmed. Please repeat your action.")
            return redirect(_next(request))
    return render(request, "platform/reauth.html", {
        "form": form, "next": request.GET.get("next", ""), "u": _urls(request), "totp": mfa.is_enrolled(request.user),
        "has_passkey": bool(passkeys.config()) and factors.passkeys_of(request.user).exists()})


@_signed_in
@require_POST
def mfa_logout(request):
    platform_audit(request, "owner_logout", detail="signed out from the MFA page")
    logout(request)
    return redirect("login")


# --- passkeys (JSON, CSRF-protected) ---------------------------------------------------------------------------------
def _json(request):
    try:
        data = json.loads(request.body or b"{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _no(message, status=400):
    return JsonResponse({"error": message}, status=status)


@_signed_in
@require_POST
def passkey_register_options(request):
    if _locked(request):
        return _no("Too many attempts. Please wait and try again.", 429)
    if _may_add_factor(request):
        return _no("Please confirm it's you first, then add the passkey.", 403)
    if not factors.has_factor(request.user) and not _password_ok(request, _json(request).get("password", "")):
        throttle.record_mfa_failure(request, request.user)
        return _no("Password is not correct.", 403)
    try:
        return JsonResponse(passkeys.registration_options(request))
    except passkeys.PasskeyError as exc:
        return _no(str(exc))


@_signed_in
@require_POST
def passkey_register_verify(request):
    if _may_add_factor(request):
        return _no("Please confirm it's you first, then add the passkey.", 403)
    data, first = _json(request), not factors.has_factor(request.user)
    try:
        row = passkeys.register(request, data.get("credential"), data.get("name"))
    except passkeys.PasskeyError as exc:
        platform_audit(request, "passkey_registration_failed", detail=str(exc))
        return _no(str(exc))
    platform_audit(request, "passkey_registered", detail=f"'{row.name}'")
    target = factors.url_for(request, "security")
    if first:
        factors.mark_verified(request, "passkey", row)
        _show_codes(request, mfa.regenerate_recovery_codes(request.user))
        target = factors.url_for(request, "mfa_recovery_codes")
    return JsonResponse({"redirect": target})


def _purpose(request, data):
    """'login' finishes sign-in; 'reauth' is step-up (needs an already verified session)."""
    if data.get("purpose") != "reauth":
        return "login"
    return "reauth" if factors.session_verified(request) else None


@_signed_in
@require_POST
def passkey_auth_options(request):
    data = _json(request)
    purpose = _purpose(request, data)
    if _locked(request):
        return _no("Too many attempts. Please wait and try again.", 429)
    if purpose is None:
        return _no("Please finish signing in first.", 403)
    if purpose == "reauth" and not _password_ok(request, data.get("password", "")):
        throttle.record_mfa_failure(request, request.user)
        return _no("Password is not correct.", 403)
    try:
        return JsonResponse(passkeys.authentication_options(request, purpose))
    except passkeys.PasskeyError as exc:
        return _no(str(exc))


@_signed_in
@require_POST
def passkey_auth_verify(request):
    data = _json(request)
    purpose = _purpose(request, data)
    if purpose is None:
        return _no("Please finish signing in first.", 403)
    if _locked(request):
        return _no("Too many attempts. Please wait and try again.", 429)
    try:
        row = passkeys.authenticate_passkey(request, data.get("credential"), purpose)
    except passkeys.PasskeyError as exc:
        throttle.record_mfa_failure(request, request.user)
        platform_audit(request, "mfa_failed", detail=f"passkey: {exc}")
        return _no(str(exc))
    throttle.record_mfa_success(request, request.user)
    if purpose == "login":
        factors.mark_verified(request, "passkey", row)
        platform_audit(request, "passkey_authenticated", detail=f"'{row.name}'")
    else:
        request.session[security.SESSION_REAUTH_AT] = security.now()
        platform_audit(request, "reauth_ok", detail=f"step-up with passkey '{row.name}'")
    return JsonResponse({"redirect": _next(request, raw=str(data.get("next", "")))})


@_signed_in
@require_POST
def passkey_rename(request, pk):
    row = get_object_or_404(factors.passkeys_of(request.user), pk=pk)
    name = request.POST.get("name", "").strip()[:60]
    if name:
        row.name = name
        row.save(update_fields=["name"])
        platform_audit(request, "passkey_renamed", detail=f"'{name}'")
    return redirect(factors.url_for(request, "security"))


@_signed_in
@require_POST
@reauth_required
def passkey_revoke(request, pk):
    row = get_object_or_404(factors.passkeys_of(request.user), pk=pk)
    last = not mfa.is_enrolled(request.user) and factors.passkeys_of(request.user).count() == 1
    if last and factors.mfa_required(request):
        messages.error(request, "This is your only second factor. Add an authenticator app or another passkey first.")
    else:
        row.revoked_at = timezone.now()
        row.save(update_fields=["revoked_at"])
        factors.revoke_other_sessions(request)
        platform_audit(request, "passkey_revoked", detail=f"'{row.name}'")
        messages.success(request, "Passkey removed. Other sessions were signed out.")
    return redirect(factors.url_for(request, "security"))


@_signed_in
@require_POST
def session_revoke(request, pk):
    row = get_object_or_404(UserSession, pk=pk, user=request.user, revoked_at__isnull=True)
    row.revoked_at = timezone.now()
    row.save(update_fields=["revoked_at"])
    platform_audit(request, "session_revoked", detail="one session signed out")
    return redirect(factors.url_for(request, "security"))


@_signed_in
@require_POST
def sessions_revoke_others(request):
    n = factors.revoke_other_sessions(request)
    platform_audit(request, "session_revoked", detail=f"{n} other session(s) signed out")
    messages.success(request, f"{n} other session(s) signed out.")
    return redirect(factors.url_for(request, "security"))
