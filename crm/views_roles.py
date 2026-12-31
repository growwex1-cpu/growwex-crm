"""
Role management: list, create / edit (with a review step), activate / deactivate, delete.

Every rule is enforced on the server in crm.rbac (validate_role / save_role / delete_role / set_role_active); the
templates only mirror it. In particular, whatever the form posts:
  * a role can only contain permissions the editor holds themselves (no privilege escalation),
  * Super Admin / Admin (admin level) roles can't be edited or deleted,
  * a role can't be deactivated / deleted while staff still have it,
  * saving a broad permission set needs an explicit confirmation on the review screen.
"""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from tenancy.owner_security import reauth_required
from . import access, filters, permissions as catalog, rbac
from .decorators import permission_required
from .models import Role


def _safe_next(request):
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    return nxt if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()) else ""


@permission_required("roles_view", "roles_manage")
def role_list(request):
    roles = (Role.objects
             .annotate(member_count=Count("members", distinct=True),
                       perm_count=Count("group__permissions", distinct=True,
                                        filter=Q(group__permissions__content_type__app_label="crm",
                                                 group__permissions__content_type__model="accesscontrol")))
             .order_by("-is_system", "name", "id"))
    page, qs = filters.pager(request, roles)
    for r in page.object_list:
        r.perm_total = len(catalog.ALL_CODES) if r.admin_level else r.perm_count
    return render(request, "roles/role_list.html", {
        "roles": page.object_list, "page": page, "querystring": qs, "can_manage": access.has_perm(request.user, "roles_manage"), "active_page": "roles",
        "total_perms": len(catalog.ALL_CODES),
    })


def _posted_codes(request):
    return [c for c in request.POST.getlist("perm") if isinstance(c, str)]


def _editor_context(request, role, *, name, description, is_active, codes, readonly, nxt, extra=None):
    mine = rbac.effective_codenames(request.user)
    groups = catalog.grouped(codes)
    for g in groups:
        for p in g["perms"]:
            p["holdable"] = p["code"] in mine  # perms the editor doesn't hold are shown but can't be ticked
    ctx = {"role": role, "name": name, "description": description, "is_active": is_active, "groups": groups,
           "readonly": readonly, "next": nxt, "active_page": "roles", "broad_threshold": catalog.BROAD_THRESHOLD,
           "is_system": bool(role and role.is_system)}
    ctx.update(extra or {})
    return ctx


def _editor(request, role):
    """Shared create / edit screen. Steps: edit -> review (POST step=review) -> save (POST step=save)."""
    nxt = _safe_next(request)
    creating = role is None
    can_manage = access.has_perm(request.user, "roles_manage")
    editable = can_manage and (creating or rbac.can_edit_role(request.user, role))

    if request.method != "POST":
        codes = [] if creating else sorted(rbac.role_codes(role))
        return render(request, "roles/role_form.html", _editor_context(
            request, role, name=role.name if role else "", description=role.description if role else "",
            is_active=True if creating else role.is_active, codes=codes, readonly=not editable, nxt=nxt))

    if not editable:
        raise PermissionDenied("You can't change this role.")

    name = request.POST.get("name", "")
    description = request.POST.get("description", "")[:300]
    is_active = request.POST.get("is_active") == "on"  # a ticked checkbox posts "on"; unticked posts nothing
    codes = _posted_codes(request)
    step = request.POST.get("step", "review")

    def back_to_form(error=None):
        if error:
            messages.error(request, error)
        return render(request, "roles/role_form.html", _editor_context(
            request, role, name=name, description=description, is_active=is_active, codes=codes, readonly=False, nxt=nxt))

    try:
        clean_name, clean_codes, before = rbac.validate_role(request.user, role, name=name, is_active=is_active, codes=codes)
    except rbac.RoleError as exc:
        return back_to_form(str(exc))
    if step == "edit":
        return back_to_form()

    broad = catalog.is_broad(clean_codes)
    review_ctx = {
        "added": [catalog.BY_CODE[c].label for c in sorted(set(clean_codes) - before)],
        "removed": [catalog.BY_CODE[c].label for c in sorted(before - set(clean_codes))],
        "broad": broad, "critical": [catalog.BY_CODE[c].label for c in clean_codes if c in catalog.CRITICAL_CODES],
        "count": len(clean_codes), "creating": creating, "posted_codes": clean_codes,
    }
    if step == "save":
        if broad and request.POST.get("confirm_broad") != "1":
            messages.error(request, "Please tick the box to confirm this broad permission set.")
        else:
            try:
                saved, _, _ = rbac.save_role(request.user, role, name=clean_name, description=description, is_active=is_active, codes=clean_codes)
            except rbac.RoleError as exc:
                return back_to_form(str(exc))
            messages.success(request, f"Role '{saved.name}' {'created' if creating else 'updated'}.")
            if nxt and creating:
                return redirect(f"{nxt}{'&' if '?' in nxt else '?'}role={saved.key}")
            return redirect(nxt or "role_list")
    return render(request, "roles/role_review.html", _editor_context(
        request, role, name=clean_name, description=description, is_active=is_active, codes=clean_codes,
        readonly=True, nxt=nxt, extra=review_ctx))


@permission_required("roles_manage")
@reauth_required
def role_create(request):
    return _editor(request, None)


@permission_required("roles_view", "roles_manage")
@reauth_required
def role_edit(request, role_id):
    return _editor(request, get_object_or_404(Role, pk=role_id))


@permission_required("roles_manage")
@require_POST
@reauth_required
def role_toggle(request, role_id):
    role = get_object_or_404(Role, pk=role_id)
    try:
        rbac.set_role_active(request.user, role, active=not role.is_active)
        messages.success(request, f"Role '{role.name}' is now {'active' if role.is_active else 'inactive'}.")
    except rbac.RoleError as exc:
        messages.error(request, str(exc))
    return redirect("role_list")


@permission_required("roles_manage")
@require_POST
@reauth_required
def role_delete(request, role_id):
    role = get_object_or_404(Role, pk=role_id)
    try:
        rbac.delete_role(request.user, role)
        messages.success(request, f"Role '{role.name}' was deleted.")
    except rbac.RoleError as exc:
        messages.error(request, str(exc))
    return redirect("role_list")
