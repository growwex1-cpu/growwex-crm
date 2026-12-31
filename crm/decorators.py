from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect


def _has_admin_profile(user):
    profile = getattr(user, "staff_profile", None)
    return bool(profile and profile.is_admin) or bool(user.is_superuser)


def _deny_inactive(request, text="Your account has been deactivated. Contact an admin."):
    """Log a deactivated account out and send it to the login page (shared by every decorator)."""
    from django.contrib.auth import logout

    messages.error(request, text)
    logout(request)
    return redirect("login")


def _account_gate(request):
    """
    The same gate for every protected view: a deactivated account, or one whose ROLE has been deactivated, is signed
    out even though its session is still valid. Returns a redirect response, or None when the account may proceed.
    """
    from . import rbac

    profile = getattr(request.user, "staff_profile", None)
    if profile and not profile.is_account_active:
        return _deny_inactive(request)
    if rbac.role_blocked(request.user):
        return _deny_inactive(request, "Your role has been deactivated. Contact an admin.")
    return None


def admin_required(view_func):
    """
    Requires an authenticated, ACTIVE admin-level account (admin flag or Super Admin). Kept for the few screens that
    are admin-only by nature; everything permission-shaped uses @permission_required below.
    Staff who try to reach an admin-only URL directly get a 403 - a real server-side check, not a hidden link.
    """

    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        blocked = _account_gate(request)
        if blocked:
            return blocked
        if not _has_admin_profile(request.user):
            raise PermissionDenied("This section is only available to admins.")
        return view_func(request, *args, **kwargs)

    return _wrapped


def active_account_required(view_func):
    """
    Blocks login-but-deactivated accounts (and accounts on a deactivated role) from using the CRM even though
    Django's session is technically still valid.
    """

    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        blocked = _account_gate(request)
        if blocked:
            return blocked
        return view_func(request, *args, **kwargs)

    return _wrapped


def permission_required(*codes, all_of=False):
    """
    Require CRM permission(s) by codename (crm/permissions.py). By default ANY one of them is enough; pass
    ``all_of=True`` to need every one. Anonymous users go to login, deactivated accounts/roles are signed out,
    anyone else without the permission gets a 403 (the project's normal permission-denied handling).
    """

    def decorator(view_func):
        @wraps(view_func)
        @login_required
        def _wrapped(request, *args, **kwargs):
            blocked = _account_gate(request)
            if blocked:
                return blocked
            checks = [request.user.has_perm(f"crm.{c}") for c in codes]
            if not (all(checks) if all_of else any(checks)):
                raise PermissionDenied("You don't have permission to do that.")
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator
