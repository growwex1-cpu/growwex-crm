"""Organisation admin dashboard (/organisation/). Scoped to the CURRENT organisation only (from the user's own membership)."""
from functools import wraps

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from .owner_security import reauth_required
from .access import is_org_admin
from .apikeys import issue_key, revoke_keys
from .audit import platform_audit
from .models import OrganizationApiKey
from .packages import active_user_count, current_subscription, modules_for, products_for, user_limit


def org_admin_required(view):
    """Organisation admin of the CURRENT organisation (or a platform owner who opened its workspace). Anyone else: 404."""
    @wraps(view)
    def wrapped(request, *a, **kw):
        org = getattr(request, "organization", None)
        if org is None or not request.user.is_authenticated:
            raise Http404()
        if not (is_org_admin(request.user, org.pk) or getattr(request, "is_platform_owner", False)):
            raise Http404()
        return view(request, *a, **kw)
    return wrapped


def _render_dashboard(request, new_key=None):
    from crm.models import Contact, Lead, StaffProfile

    org = request.organization
    sub = current_subscription(org.pk)
    members = org.memberships.filter(is_active=True).select_related("user")
    return render(request, "org/dashboard.html", {
        "active_page": "org_dashboard", "org": org, "sub": sub, "products": sorted(products_for(org.pk)), "modules": sorted(modules_for(org.pk)),
        "users_used": active_user_count(org.pk), "users_limit": user_limit(org.pk),
        "admins": [m.user for m in members if m.org_role == "admin"][:10], "n_admins": sum(1 for m in members if m.org_role == "admin"),
        "n_leads": Lead.objects.count(), "n_contacts": Contact.objects.filter(is_deleted=False).count(),
        "n_staff_active": StaffProfile.objects.filter(status=StaffProfile.STATUS_ACTIVE).count(),
        "keys": OrganizationApiKey.objects.filter(organization=org, revoked_at__isnull=True), "new_key": new_key})


@org_admin_required
def dashboard(request):
    return _render_dashboard(request)


@org_admin_required
@require_POST
@reauth_required
def api_key_issue(request):
    org = request.organization
    revoke_keys(org, "leads")                           # one live key at a time: issuing a new one replaces the old
    raw = issue_key(org, "leads")
    platform_audit(request, "org_api_key_issued", organization=org, detail=f"by {request.user.username}")
    messages.success(request, "New API key created. Copy it now; it is shown only once.")
    return _render_dashboard(request, new_key=raw)      # rendered into this response only: never stored in the session


@org_admin_required
@require_POST
@reauth_required
def api_key_revoke(request):
    org = request.organization
    n = revoke_keys(org)
    platform_audit(request, "org_api_key_revoked", organization=org, detail=f"{n} key(s) by {request.user.username}")
    messages.success(request, "API key revoked." if n else "There was no active key.")
    return redirect("orgadmin:org_dashboard")
