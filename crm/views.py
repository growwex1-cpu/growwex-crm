import logging

from django.conf import settings as django_settings

from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from tenancy.access import org_users

from tenancy.context import get_current_org
from .quick_add import embeddable
from . import access, assignee_search, cache_utils, dashboard_data, filters, followups as fu_rules, lead_guard, list_rows, rbac, requirements as requirement_catalog, services
from .datefmt import parse_ddmmyyyy
from .decorators import active_account_required, admin_required, permission_required
from .forms import (
    EmailAuthenticationForm, LeadForm, ProfileForm, RegisterForm, StaffCreateForm, StaffEditForm, TransferForm,
)
from .models import (
    Activity, AssignmentHistory, Contact, DocumentHistory, ImportBatch, Lead, Role, StaffProfile, user_label,
)
from .n8n_integration import send_lead_to_n8n
from .settings_store import get_bool

# =========================================================
# AUTH
# =========================================================


def register_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    # Multi-organisation: a visitor belongs to no organisation, so there is nothing for a new account to join.
    if get_current_org() is None:
        messages.info(request, "Self-registration is not available. Request a demo, or ask your admin to create your account.")
        return redirect("login")
    if not get_bool("allow_public_registration"):
        messages.error(request, "Self-registration is turned off. Ask an admin to create your account.")
        return redirect("login")

    if request.method == "POST":
        form = RegisterForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Account created. You can now sign in.")
            return redirect("login")
    else:
        form = RegisterForm()

    return render(request, "auth/register.html", {"form": form})


def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")

    if request.method == "POST":
        form = EmailAuthenticationForm(request, data=request.POST)
        if form.is_valid():
            user = form.get_user()
            profile = getattr(user, "staff_profile", None)
            if profile and not profile.is_account_active:
                messages.error(request, "This account has been deactivated. Contact an admin.")
            else:
                auth_login(request, user)
                if not form.cleaned_data.get("remember_me"):
                    request.session.set_expiry(0)  # expires when the browser closes
                # Only same-site destinations are honoured; anything external (or a non-http scheme such as
                # javascript:) falls back to the dashboard instead of bouncing the user to another site.
                next_url = request.POST.get("next") or request.GET.get("next") or ""
                if next_url and url_has_allowed_host_and_scheme(
                    next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
                ):
                    return redirect(next_url)
                return redirect("dashboard")
    else:
        form = EmailAuthenticationForm(request)

    return render(request, "auth/login.html", {"form": form})


@login_required
def logout_view(request):
    # POST only (CSRF-protected): a GET such as <img src="/logout/"> on another site must not sign the user out.
    if request.method != "POST":
        return redirect("dashboard")
    auth_logout(request)
    messages.success(request, "You've been signed out.")
    return redirect("login")


@active_account_required
def profile_view(request):
    if request.method == "POST":
        form = ProfileForm(request.POST, user=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, "Profile updated.")
            return redirect("profile")
    else:
        form = ProfileForm(user=request.user)

    return render(request, "auth/profile.html", {"form": form, "active_page": "profile"})


# =========================================================
# ADMIN — STAFF MANAGEMENT
# =========================================================


@permission_required("staff_view")
def staff_list(request):
    staff_members = org_users().select_related("staff_profile").order_by(
        "-staff_profile__role", "first_name", "username"
    )
    # Database-level pagination: only one page of accounts is fetched (and rendered). Ordering ends in the
    # unique username, so pages never repeat or skip an account.
    page = filters.paginate(request, staff_members)
    return render(
        request,
        "staff/staff_list.html",
        {"staff_members": page.object_list, "page": page,
         "querystring": filters.querystring_without(request, "page"), "active_page": "staff"},
    )


@permission_required("staff_create")
def staff_add(request):
    if request.method == "POST":
        from . import super_admin_guard

        super_admin_guard.reject_forged(request)          # a crafted POST naming Super Admin: audited, 403
        form = StaffCreateForm(request.POST, actor=request.user)
        if form.is_valid():
            with transaction.atomic():
                new_user = form.save()
            services.log_audit(request.user, "staff_created", f"Staff created: {user_label(new_user)}",
                               {"email": new_user.email, "role": form.cleaned_data["role"].name}, "user", new_user.pk)
            messages.success(request, "Staff account created.")
            return redirect("staff_list")
    else:
        initial = {"role": request.GET.get("role")} if request.GET.get("role") else None  # returning from 'Create custom role'
        form = StaffCreateForm(initial=initial, actor=request.user)

    return render(
        request,
        "staff/staff_form.html",
        {"form": form, "active_page": "staff", "mode": "add", **_role_form_context(request.user)},
    )


def _role_form_context(actor, target=None):
    """Extra template context for the staff form: role -> permissions preview data and the 'create custom role' link."""
    from . import permissions as catalog, rbac

    roles = {}
    offered = list(rbac.assignable_roles(actor))
    if target is not None:
        current = rbac.resolve_role(target.staff_profile)
        if current is not None and current.is_active and all(r.pk != current.pk for r in offered):
            offered.append(current)
    for r in offered:
        codes = rbac.role_codes(r)
        roles[r.key] = {"name": r.name, "description": r.description, "admin_level": r.admin_level,
                        "labels": [catalog.BY_CODE[c].label for c in catalog.BY_CODE if c in codes]}
    ctx = {"role_preview": roles, "can_create_role": access.has_perm(actor, "roles_manage")}
    if target is not None:
        codes = rbac.effective_codenames(target)
        ctx.update({"effective_groups": [g for g in catalog.grouped(codes) if g["selected"]],
                    "effective_count": len(codes), "effective_role": rbac.display_role(target)})
    return ctx


@permission_required("staff_edit")
def staff_edit(request, user_id):
    target_user = get_object_or_404(org_users(), pk=user_id)
    if not rbac.can_manage_user(request.user, target_user):
        # A Manager can't edit an Admin, an Admin can't edit a Super Admin.
        raise PermissionDenied("You can't manage an account with more access than your own.")

    if request.method == "POST":
        from . import super_admin_guard

        super_admin_guard.reject_forged(request, target_user)
        form = StaffEditForm(request.POST, instance=target_user, actor=request.user)
        if form.is_valid():
            new_role_obj, new_status = form.cleaned_data["role"], form.cleaned_data["status"]
            new_role = StaffProfile.ROLE_ADMIN if new_role_obj.admin_level else StaffProfile.ROLE_STAFF
            changing_role = form.current_role is None or new_role_obj.pk != form.current_role.pk
            # Nobody can change their own role or deactivate themselves: no self-promotion, and no accidental lock-out
            # of Staff Management.
            if target_user == request.user and changing_role and form.current_role and form.current_role.admin_level and not new_role_obj.admin_level:
                messages.error(request, "You can't remove your own admin role.")
            elif target_user == request.user and changing_role:
                messages.error(request, "You can't change your own role.")
            elif target_user == request.user and new_status != StaffProfile.STATUS_ACTIVE:
                messages.error(request, "You can't deactivate your own account.")
            else:
                try:
                    # Guard + save in ONE transaction so two admins can't strip each other's access at once.
                    with transaction.atomic():
                        if target_user.is_superuser and new_role_obj.key != "super_admin":
                            rbac.assert_super_admin_survives(target_user, still_super=False, new_status=new_status)
                        services.assert_not_last_active_admin(target_user, new_role, new_status)
                        old_name = form.current_role.name if form.current_role else ""
                        form.save()
                except services.LastAdminError as exc:
                    messages.error(request, str(exc))
                else:
                    services.log_audit(request.user, "staff_edited", f"Staff updated: {user_label(target_user)}",
                                       {"role": new_role, "status": new_status}, "user", target_user.pk)
                    if changing_role:
                        services.log_audit(request.user, "staff_role_changed",
                                           f"Role changed for {user_label(target_user)}: {old_name or '-'} -> {new_role_obj.name}",
                                           {"from": old_name, "to": new_role_obj.name}, "user", target_user.pk)
                    messages.success(request, "Staff account updated.")
                    return redirect("staff_list")
    else:
        form = StaffEditForm(instance=target_user, actor=request.user)

    return render(
        request,
        "staff/staff_form.html",
        {"form": form, "active_page": "staff", "mode": "edit", "target_user": target_user,
         **_role_form_context(request.user, target_user)},
    )


@permission_required("staff_edit")
@require_POST
def staff_toggle_status(request, user_id):
    """POST only: a link, prefetch or image tag can never flip an account's status via GET."""
    target_user = get_object_or_404(org_users(), pk=user_id)
    if not rbac.can_manage_user(request.user, target_user):
        raise PermissionDenied("You can't manage an account with more access than your own.")
    profile = target_user.staff_profile

    if target_user == request.user:
        messages.error(request, "You can't deactivate your own account.")
        return redirect("staff_list")

    if profile.is_account_active:
        # Never silently strand data: if they still hold records, ask what to do first.
        held = _staff_holdings(target_user)
        if held["leads"] or held["contacts"]:
            messages.warning(request, f"{user_label(target_user)} still has assigned records — choose how to handle them.")
            return redirect("staff_remove", user_id=target_user.pk)
    try:
        with transaction.atomic():
            profile = StaffProfile.objects.select_for_update().get(pk=profile.pk)
            new_status = (
                StaffProfile.STATUS_INACTIVE if profile.is_account_active else StaffProfile.STATUS_ACTIVE
            )
            services.assert_not_last_active_admin(target_user, new_status=new_status)
            profile.status = new_status
            profile.save()
    except services.LastAdminError as exc:
        messages.error(request, str(exc))
        return redirect("staff_list")
    services.log_audit(request.user, "staff_edited", f"{user_label(target_user)} set {profile.status}",
                       {"status": profile.status}, "user", target_user.pk)
    messages.success(request, f"{target_user.get_full_name() or target_user.username} is now {profile.status}.")
    return redirect("staff_list")


# =========================================================
# STAFF — safe removal / deactivation
# =========================================================


def _staff_holdings(user):
    return {
        "leads": Lead.objects.filter(assigned_to=user).count(),
        "contacts": Contact.objects.filter(current_assigned_to=user, is_deleted=False).count(),
        "call_records": user.call_records.count(),
        "call_devices": user.call_devices.count(),
    }


@permission_required("staff_delete")
def staff_remove(request, user_id):
    """Deactivate/delete a staff member without ever losing their assigned data."""
    target = get_object_or_404(org_users(), pk=user_id)
    if not rbac.can_manage_user(request.user, target):
        raise PermissionDenied("You can't manage an account with more access than your own.")
    if target == request.user:
        messages.error(request, "You can't remove your own account.")
        return redirect("staff_list")
    held = _staff_holdings(target)
    others = services.active_staff().exclude(pk=target.pk)

    if request.method == "POST":
        choice = request.POST.get("choice")
        dest = others.filter(pk=request.POST.get("reassign_to") or 0).first()
        if choice == "cancel":
            return redirect("staff_list")
        if choice in ("reassign_deactivate", "keep_inactive", "reassign_delete"):
            # Checked BEFORE any reassignment job starts, so a refused change leaves nothing half-done.
            try:
                with transaction.atomic():
                    services.assert_not_last_active_admin(
                        target, new_role=StaffProfile.ROLE_STAFF, new_status=StaffProfile.STATUS_INACTIVE)
            except services.LastAdminError as exc:
                messages.error(request, str(exc))
                return redirect("staff_remove", user_id=target.pk)
        if choice == "reassign_delete" and (held["call_records"] or held["call_devices"] or target.attendance_records.exists()):
            # Same protection as staff_delete: deleting the account would cascade away call devices /
            # call records (and Attendance is PROTECT). Refuse before anything is reassigned.
            messages.error(
                request,
                f"{user_label(target)} has call or attendance history that is kept for records, so the account can't be "
                "deleted. Use 'Reassign, then deactivate' instead — deactivation fully blocks their access.",
            )
            return redirect("staff_remove", user_id=target.pk)
        if choice in ("reassign_deactivate", "reassign_delete"):
            if not dest:
                messages.error(request, "Pick who should receive the records.")
                return redirect("staff_remove", user_id=target.pk)
            for name in ("lead", "contact"):
                job = services.new_job(
                    "reassign", f"Reassign {name}s from {user_label(target)}", held[name + "s"],
                    {"model": name, "scope": {"type": "filter", "query": f"assigned_to={target.pk}" if name == "lead" else f"assigned_to={target.pk}"},
                     "method": "one", "staff_ids": [dest.pk], "reason": "Staff member removed"}, request.user)
                services.start_job(job)
        if choice in ("reassign_deactivate", "keep_inactive", "reassign_delete"):
            if choice == "reassign_delete":
                if Lead.objects.filter(assigned_to=target).exists() or Contact.objects.filter(current_assigned_to=target).exists():
                    messages.error(request, "Records are still assigned to this person — deletion was cancelled.")
                    return redirect("staff_remove", user_id=target.pk)
                name = user_label(target)
                try:
                    with transaction.atomic():
                        services.assert_not_last_active_admin(
                            target, new_role=StaffProfile.ROLE_STAFF, new_status=StaffProfile.STATUS_INACTIVE)
                        services.log_audit(request.user, "staff_deleted", f"Staff deleted: {name}", {"email": target.email}, "user", target.pk)
                        target.delete()
                except services.LastAdminError as exc:
                    messages.error(request, str(exc))
                    return redirect("staff_remove", user_id=target.pk)
                messages.success(request, f"{name} was deleted. Their history stays readable.")
                return redirect("staff_list")
            try:
                with transaction.atomic():
                    profile = StaffProfile.objects.select_for_update().get(user=target)
                    services.assert_not_last_active_admin(target, new_status=StaffProfile.STATUS_INACTIVE)
                    profile.status = StaffProfile.STATUS_INACTIVE
                    profile.save()
            except services.LastAdminError as exc:
                messages.error(request, str(exc))
                return redirect("staff_remove", user_id=target.pk)
            services.log_audit(request.user, "staff_edited", f"{user_label(target)} deactivated",
                               {"kept_records": choice == "keep_inactive", "leads": held["leads"], "contacts": held["contacts"]},
                               "user", target.pk)
            messages.success(request, f"{user_label(target)} is now inactive.")
            return redirect("staff_list")
    return render(request, "staff/staff_remove.html", {
        "target": target, "held": held, "others": others, "active_page": "staff",
    })


@permission_required("staff_delete")
def staff_delete(request, user_id):
    """
    Permanently deletes a DEACTIVATED staff account — only when it is
    genuinely safe to do so.

    Leads/contacts still assigned to them are never silently lost: if any
    remain, this redirects into the existing reassign wizard instead of
    deleting anything. Call history is protected the same way but can't be
    reassigned — CallDevice/CallRecord are both a hard CASCADE straight to
    this User in the schema (by calling-system design, left untouched here),
    so deleting the account would silently delete their call devices and
    every synced call record with it. Rather than change that schema, the
    safe path when call history exists is simply to leave the account
    deactivated (deactivation already fully revokes their access).
    """
    target = get_object_or_404(org_users(), pk=user_id)
    if not rbac.can_manage_user(request.user, target):
        raise PermissionDenied("You can't manage an account with more access than your own.")
    if request.method != "POST":
        return redirect("staff_list")
    if target == request.user:
        messages.error(request, "You can't delete your own account.")
        return redirect("staff_list")
    profile = target.staff_profile
    if profile.is_account_active:
        messages.error(request, f"Deactivate {user_label(target)} first, then delete the account.")
        return redirect("staff_list")

    held = _staff_holdings(target)
    if held["leads"] or held["contacts"]:
        messages.warning(request, f"{user_label(target)} still has assigned records — reassign them first.")
        return redirect("staff_remove", user_id=target.pk)
    if held["call_records"] or held["call_devices"]:
        messages.error(
            request,
            f"{user_label(target)} has {held['call_records']:,} call record(s) and {held['call_devices']} "
            "device(s) linked to this account. Deleting it would also permanently delete that call history, "
            "so the account stays deactivated instead — deactivation already fully blocks their login and access.",
        )
        return redirect("staff_list")

    if target.attendance_records.exists():
        messages.error(
            request,
            f"{user_label(target)} has attendance history, which is kept for records — "
            "the account stays deactivated instead (deactivation already fully blocks their access).",
        )
        return redirect("staff_list")

    name, pk = user_label(target), target.pk
    services.log_audit(request.user, "staff_deleted", f"Staff deleted: {name}", {"email": target.email}, "user", pk)
    target.delete()
    messages.success(request, f"{name}'s account was permanently deleted.")
    return redirect("staff_list")


# =========================================================
# DASHBOARD
# =========================================================


def _followup_counts(model_qs):
    """
    Row total + ACTIONABLE follow-up buckets from ONE aggregate. Eligibility (pending + dated + not
    Not-Interested / rejected) lives in crm/followups.py so this, the Follow-ups page, the list filters and
    the dashboard widget all agree.
    """
    return fu_rules.counts(model_qs, timezone.localdate())


def _dashboard_lead_counts(leads, today):
    """Every lead number the dashboard shows, in ONE aggregate (was ~6 queries)."""
    pending = fu_rules.actionable_q(Lead)
    return leads.aggregate(
        total=Count("id"),
        created_today=Count("id", filter=Q(created_at__date=today)),
        processing=Count("id", filter=Q(status=Lead.STATUS_PROCESSING)),
        approved=Count("id", filter=Q(status=Lead.STATUS_APPROVED)),
        rejected=Count("id", filter=Q(status=Lead.STATUS_REJECTED)),
        fu_today=Count("id", filter=pending & Q(next_followup_date=today)),
        fu_overdue=Count("id", filter=pending & Q(next_followup_date__lt=today)),
    )


@active_account_required
def dashboard(request):
    user = request.user
    admin = access.is_admin(user)
    leads = access.visible_leads(user)
    contacts = access.visible_contacts(user)
    today = timezone.localdate()

    complete = services.filter_doc_status(leads, "complete").count()
    lc = _dashboard_lead_counts(leads, today)
    total_leads = lc["total"]
    contact_fu = _followup_counts(contacts)
    lead_fu = {"today": lc["fu_today"], "overdue": lc["fu_overdue"]}
    transfers = AssignmentHistory.objects.filter(action=AssignmentHistory.ACTION_TRANSFER, lead__isnull=False)
    if not admin:
        transfers = transfers.filter(from_user=user)

    if admin:
        stats = [
            {"label": "Total Leads", "value": total_leads},
            {"label": "Total Contacts", "value": contact_fu["total"]},
            {"label": "Today's Leads", "value": lc["created_today"]},
            {"label": "Pending Follow-ups", "value": lead_fu["today"] + lead_fu["overdue"] + contact_fu["today"] + contact_fu["overdue"]},
            {"label": "Documents Pending", "value": total_leads - complete},
            {"label": "Documents Complete", "value": complete},
            {"label": "Processing", "value": lc["processing"]},
            {"label": "Approved", "value": lc["approved"]},
            {"label": "Rejected", "value": lc["rejected"]},
            {"label": "Transferred", "value": transfers.count()},
            {"label": "Total Staff", "value": org_users().filter(staff_profile__status="active").count()},
            {"label": "Imported Batches", "value": ImportBatch.objects.count()},
        ]
    else:
        stats = [
            {"label": "My Leads", "value": total_leads},
            {"label": "My Contacts", "value": contact_fu["total"]},
            {"label": "Today's Follow-ups", "value": lead_fu["today"] + contact_fu["today"]},
            {"label": "Overdue Follow-ups", "value": lead_fu["overdue"] + contact_fu["overdue"]},
            {"label": "Documents Pending", "value": total_leads - complete},
            {"label": "Documents Complete", "value": complete},
            {"label": "Processing", "value": lc["processing"]},
            {"label": "Approved", "value": lc["approved"]},
            {"label": "Rejected", "value": lc["rejected"]},
            {"label": "Transferred by me", "value": transfers.count()},
        ]
    # Dashboard widgets (read-only). Every query starts from the SAME authorised `leads` queryset as the
    # numbers above; see crm/dashboard_data.py for the individual definitions.
    period = dashboard_data.resolve_period(request.GET.get("period"))
    extras = dashboard_data.build(user, leads, admin, today, period, stats, contacts=contacts)
    # "Needs attention": Leads AND Contacts together, from the same permission-scoped querysets.
    due_followups = fu_rules.merged_items(leads, contacts, 6, user=user, next_followup_date__lte=today)
    hour = timezone.localtime().hour
    ctx = {
        "stats": stats,
        "recent_leads": leads.select_related("reference_by", "assigned_to").order_by("-created_at")[:8],
        "active_page": "dashboard",
        "is_admin_view": admin,
        "due_followups": due_followups,
        "today": today,
        "greeting": "Good morning" if hour < 12 else ("Good afternoon" if hour < 17 else "Good evening"),
        "lead_fu_today": lead_fu["today"],
        "lead_fu_overdue": lead_fu["overdue"],
        "fu_today": lead_fu["today"] + contact_fu["today"],
        "fu_overdue": lead_fu["overdue"] + contact_fu["overdue"],
        **extras,
    }
    # "Recent imports" / "Recent transfers" (admin only, below the fold) are NOT queried here any more: the page ships
    # placeholders and static/js/lazy_widgets.js fetches dashboard_widget() when a card nears the viewport.
    return render(request, "dashboard/dashboard.html", ctx)


_DASHBOARD_WIDGETS = ("recent_imports", "recent_transfers")


@active_account_required
def dashboard_widget(request, name):
    """
    One below-the-fold dashboard card, rendered on demand. Same queries and same admin-only rule as when these cards
    were part of dashboard() - only WHEN they run changed. Never cached (private, per user, may be an admin's view).
    """
    if name not in _DASHBOARD_WIDGETS:
        raise Http404
    if not access.is_admin(request.user):
        raise PermissionDenied
    if name == "recent_imports":
        ctx = {"recent_imports": ImportBatch.objects.select_related("uploaded_by")[:5]}
    else:
        ctx = {"recent_transfers": AssignmentHistory.objects.filter(action="transfer", lead__isnull=False).select_related("lead")[:5]}
    resp = render(request, f"dashboard/widgets/{name}.html", ctx)
    resp["Cache-Control"] = "private, no-store"
    return resp


# =========================================================
# LEAD LISTS
# =========================================================


def lead_source_options(user):
    """
    Distinct lead sources (max 100) for the "Lead source" filter dropdown, limited to leads this user may see.
    The explicit order_by("source") matters: Lead's default ordering (-created_at) is otherwise added to the
    SELECT DISTINCT, which makes every row "distinct" (the dropdown showed repeated sources taken from the 100
    newest leads). Cached for 5 minutes per user; it is only a list of option labels - never lead data.
    """
    def produce():
        return list(access.visible_leads(user).exclude(source="").order_by("source")
                    .values_list("source", flat=True).distinct()[:100])

    return cache_utils.cached("lead_sources", (user.pk, get_bool("referrer_keeps_access")), 300, produce)


# Columns the lead LIST never shows (a JSON blob and two sync-bookkeeping columns): not fetched for the page of rows.
# If a template ever reads one of them Django simply loads it on demand, so this can only cost a query, never break.
_LEAD_LIST_DEFER = ("extra_data", "n8n_error", "n8n_payload_hash")


def _decorate_lead_page(request, page):
    """Document progress + per-row permissions for ONE page of leads (identical for the full page and for 'Load more')."""
    progress = services.doc_progress_map([l.pk for l in page.object_list])
    for lead in page.object_list:
        rec, total, status = progress[lead.pk]
        lead.doc_received, lead.doc_total = rec, total
        lead.doc_status_label = services.DOC_STATUS_LABELS[status]
        lead.doc_status_key = status
        lead.can_edit = access.can_edit_lead(request.user, lead)
        lead.can_delete = access.can_delete_lead(request.user, lead)


def _lead_rows_response(request, base_qs, per_page=None):
    """'Load more' for the lead lists: same filters / sort / permissions as the page, but none of the page's extras."""
    qs = filters.filter_leads(base_qs.select_related("reference_by", "assigned_to"), request.GET, user=request.user)
    page = filters.paginate(request, qs.defer(*_LEAD_LIST_DEFER))
    _decorate_lead_page(request, page)
    return list_rows.rows_response(request, page, "partials/lead_rows.html", {"leads": page.object_list})


def _lead_list_context(request, base_qs, active_page, title, subtitle, list_url_name, per_page=None):
    params = request.GET
    admin = access.is_admin(request.user)
    qs = filters.filter_leads(base_qs.select_related("reference_by", "assigned_to"), params, user=request.user)
    page = filters.paginate(request, qs.defer(*_LEAD_LIST_DEFER))
    _decorate_lead_page(request, page)
    sources = lead_source_options(request.user)
    staff = list(services.active_staff())  # one query, shared by the filter dropdowns and the bulk bar
    return {
        "filtered_qs": qs,  # the authoritative filtered (un-paginated) queryset - KPI cards aggregate over THIS
        "page": page, "leads": page.object_list, "total_count": page.paginator.count,
        "staff_members": staff if admin else [],
        "bulk_staff": staff,
        "status_choices": Lead.STATUS_CHOICES, "sources": sources,
        "doc_types": services.active_doc_types(),
        "querystring": filters.querystring_without(request, "page"),
        "list_url": list_url_name, "is_admin_view": admin,
        "can_export": access.can_export(request.user, "lead"),
        "bulk_perms": {a: access.can_bulk(request.user, a, "lead") for a in ("assign", "delete", "transfer", "status", "followup")},
        "active_page": active_page, "title": title, "subtitle": subtitle,
        "has_filters": any(k for k in request.GET if k not in ("page", "per_page", "sort")),
        "GET": params,
    }


@permission_required("leads_view", "leads_view_all")
def assignee_suggest(request):
    """
    JSON autocomplete for the lead "Assigned To" filter (All Leads / My Leads).
    Suggestions come ONLY from leads the caller is authorised to see (access.visible_leads), so a staff user can never
    learn an assignee name from a lead they cannot open. Bounded: <= 8 results, one grouped query, no per-row work.
    """
    qs = access.visible_leads(request.user)
    query = (request.GET.get("q") or "")[:100]
    resp = JsonResponse({"query": assignee_search.tidy(query), "results": assignee_search.suggest(qs, query)})
    resp["Cache-Control"] = "private, no-store"
    return resp


@permission_required("leads_view", "leads_view_all")
def all_leads(request):
    """
    All Leads — Admin sees every lead, staff see ONLY the leads they are
    authorized for. Authorization is applied BEFORE any filter/search/sort.
    """
    admin = access.is_admin(request.user)
    if list_rows.wants_rows(request):
        return _lead_rows_response(request, access.visible_leads(request.user))
    ctx = _lead_list_context(
        request, access.visible_leads(request.user), "all_leads", "All Leads",
        "Every lead captured across the team." if admin else "Every lead you are authorized to work on.", "all_leads",
    )
    return render(request, "leads/all_leads.html", ctx)


@permission_required("leads_view", "leads_view_all")
def my_leads(request):
    """
    My Leads — leads assigned to me, or (optionally) referred by me.
    scope=assigned|referred narrows it; the default shows both.
    """
    user = request.user
    scope = request.GET.get("scope", "")
    scope = scope if scope in ("assigned", "referred") else ""
    base = access.visible_leads(user)  # the scope tab itself is applied inside filters.filter_leads(user=...)
    if list_rows.wants_rows(request):
        return _lead_rows_response(request, base)
    ctx = _lead_list_context(request, base, "my_leads", "My Leads",
                             "Leads assigned to you and leads you referred.", "my_leads")
    # The cards describe EXACTLY the dataset the table below lists: the same authorised base queryset, the same
    # scope tab and the same filters/search (filters.filter_leads), aggregated in ONE query over the whole
    # filtered set - never just the current page. Clearing the filters restores the all-mine totals.
    n = ctx["filtered_qs"].order_by().aggregate(
        assigned=Count("id", filter=Q(assigned_to=user)),
        referred=Count("id", filter=Q(reference_by=user)),
        docs_pending=Count("id", filter=Q(status=Lead.STATUS_DOCS_PENDING)),
        docs_complete=Count("id", filter=Q(status=Lead.STATUS_DOCS_COMPLETE)),
        meeting=Count("id", filter=Q(status=Lead.STATUS_MEETING_REQUESTED)),
        approved=Count("id", filter=Q(status=Lead.STATUS_APPROVED)),
    )
    stats = [
        {"label": "Assigned to me", "value": n["assigned"]},
        {"label": "Referred by me", "value": n["referred"]},
        {"label": "Documents Pending", "value": n["docs_pending"]},
        {"label": "Documents Complete", "value": n["docs_complete"]},
        {"label": "Meeting Requested", "value": n["meeting"]},
        {"label": "Approved", "value": n["approved"]},
    ]
    ctx.update({"stats": stats, "scope": scope, "stats_filtered": bool(scope) or ctx["has_filters"]})
    return render(request, "leads/my_leads.html", ctx)


@permission_required("followups_view")
def followups(request):
    user = request.user
    today = timezone.localdate()
    leads, contacts = access.visible_leads(user), access.visible_contacts(user)

    pending = fu_rules.actionable  # same eligibility as the dashboard and the list filters

    lead_counts, contact_counts = _followup_counts(leads), _followup_counts(contacts)
    sections = []
    for key, label, cond in (
        ("overdue", "Overdue", {"next_followup_date__lt": today}),
        ("today", "Today", {"next_followup_date": today}),
        ("upcoming", "Upcoming", {"next_followup_date__gt": today}),
    ):
        order = "-next_followup_date" if key == "overdue" else "next_followup_date"
        # Leads and contacts are separate lists, 10 rows per page each, with their own page parameters (<section>_lp / _cp)
        l_page, l_qs = filters.pager(request, pending(leads).filter(**cond).select_related("assigned_to").order_by(order, "next_followup_time", "id"), f"{key}_lp")
        c_page, c_qs = filters.pager(request, pending(contacts).filter(**cond).select_related("current_assigned_to").order_by(order, "next_followup_time", "id"), f"{key}_cp")
        l, c = list(l_page.object_list), list(c_page.object_list)
        # Mark Done is offered only to someone whose POST would be accepted (can_edit_*), per row, no queries.
        may_complete = access.has_perm(user, "followups_complete")  # same gate as the followup_complete view
        for o in l:
            o.fu_can_complete = may_complete and access.can_edit_lead(user, o)
        for o in c:
            o.fu_can_complete = may_complete and access.can_edit_contact(user, o)
        sections.append({"key": key, "label": label, "lead_count": lead_counts[key], "contact_count": contact_counts[key],
                         "leads": l, "contacts": c, "leads_page": l_page, "leads_qs": l_qs, "leads_param": f"{key}_lp",
                         "contacts_page": c_page, "contacts_qs": c_qs, "contacts_param": f"{key}_cp"})

    # Preserved from the original page: leads waiting on documents / a meeting.
    waiting_qs = leads.filter(status__in=[Lead.STATUS_DOCS_PENDING, Lead.STATUS_MEETING_REQUESTED]) \
        .select_related("reference_by", "assigned_to").order_by("-updated_at", "-id")
    waiting_page, waiting_q = filters.pager(request, waiting_qs, "wpage")
    waiting = waiting_page.object_list
    return render(request, "leads/followups.html", {"sections": sections, "leads": waiting, "waiting_page": waiting_page,
                                                    "waiting_qs": waiting_q, "active_page": "followups"})


# =========================================================
# LEAD CREATE / EDIT / DELETE / DETAIL
# =========================================================


def _lead_home(user):
    return "all_leads" if access.is_admin(user) else "my_leads"


class _ContactAlreadyConverted(Exception):
    """Raised inside the conversion transaction when another request won the race."""


def _converted_lead_for(contact):
    """
    The Lead this Contact was already converted into, or None if it hasn't been.
    A contact counts as converted when its status says so OR any Lead already
    points at it (Lead.contact) — either one alone must block a second conversion.
    Returns (already_converted: bool, lead_or_None).
    """
    lead = Lead.objects.filter(contact_id=contact.pk).order_by("-created_at", "-id").first()
    return (contact.status == Contact.STATUS_CONVERTED or lead is not None), lead


def _already_converted_response(request, contact):
    """Friendly message + link to the existing Lead (when this user may see it)."""
    _, lead = _converted_lead_for(contact)
    visible = access.visible_leads(request.user).filter(pk=lead.pk).first() if lead else None
    if visible:
        messages.warning(request, f"{contact.name} was already converted to lead {visible.display_id}. "
                                  "Opening the existing lead instead of creating a duplicate.")
        return redirect("lead_detail", lead_id=visible.pk)
    messages.warning(request, f"{contact.name} has already been converted to a lead, so it can't be converted again.")
    return redirect("contact_detail", contact_id=contact.pk)


def _create_token(form):
    """The hidden one-time token. A re-rendered (invalid) form keeps its token so a later valid submit is still ONE lead."""
    import secrets

    posted = (form.data.get("create_token") if form.is_bound else "") or ""
    return posted if 0 < len(posted) <= 64 else secrets.token_urlsafe(24)


def _requirement_ctx(form, lead=None):
    """Everything lead_form.html / lead_form.js need for the searchable requirement + conditional fields."""
    current = lead.requirement_ref if (lead is not None and lead.requirement_ref_id) else None
    if form.is_bound:
        values = {k: v for k, v in form.data.items() if k.startswith(requirement_catalog.FIELD_PREFIX)}
        selected = form.data.get("requirement_ref") or ""
    else:
        values = requirement_catalog.initial_values(lead.extra_data) if lead is not None else {}
        selected = str(lead.requirement_ref_id or "") if lead is not None else ""
        if not selected:
            initial_text = form.initial.get("requirement") or (lead.requirement if lead is not None else "")
            hit, _msg = requirement_catalog.resolve_requirement(None, initial_text, current=current)
            selected = str(hit.pk) if hit else ""
    return {
        "catalog": requirement_catalog.catalog_payload(include=current),
        "selected_requirement": selected,
        "dynamic_values": values,
        "dynamic_errors": getattr(form, "dynamic_errors", {}),
        "legacy_requirement": (lead.requirement if (lead is not None and not lead.requirement_ref_id) else ""),
    }


@embeddable
@permission_required("leads_create")
def lead_create(request):
    """
    The CRM's own native "Add New Lead" form — and, with ?from_contact=<id>,
    the SAME form/template/validation used as "Convert Contact to Lead".

    Flow: validate -> (one DB transaction: claim the contact, save the lead,
    link it, write history) -> POST the saved lead to n8n's webhook so the
    existing Gmail / Google Sheets / WhatsApp automation keeps running. n8n is
    called only AFTER the transaction has committed, and send_lead_to_n8n()
    never raises, so a slow/down n8n can never roll back a saved Lead — the
    user just sees a "sync is pending" warning.

    Converting a contact is guarded on the server (not just in JS): an
    already-converted contact is refused, and the contact row is claimed with a
    single conditional UPDATE inside the transaction, so a double-click or two
    simultaneous submits can only ever create ONE lead.

    reference_by = whoever creates it (never changes later).
    assigned_to  = creator (staff) or the staff member chosen by an admin.
    """
    admin = access.can_assign_others(request.user, "lead")
    contact = None
    if request.GET.get("from_contact") or request.POST.get("from_contact"):
        contact = access.get_visible_contact_or_404(request.user, request.GET.get("from_contact") or request.POST.get("from_contact"))
        if not access.can_edit_contact(request.user, contact):
            raise PermissionDenied("You can't convert this contact.")
        if _converted_lead_for(contact)[0]:
            return _already_converted_response(request, contact)

    duplicates = None
    inline_sync = bool(getattr(django_settings, "CRM_LEAD_SYNC_INLINE_CREATE", False))
    if request.method == "POST":
        form = LeadForm(request.POST, is_admin=admin)
        if form.is_valid():
            # Layer 1: the very same form submitted twice (double click / retry / back button) -> show the lead it made.
            same_submit = lead_guard.lead_for_token(form.cleaned_data.get("create_token"))
            if same_submit is not None:
                messages.info(request, f"Lead {same_submit.display_id} was already created from this form.")
                return redirect("lead_detail", lead_id=same_submit.pk)
            # Layer 2: same phone + same requirement recently -> ask once before creating another.
            if lead_guard.guard_enabled() and not contact and not form.cleaned_data.get("confirm_duplicate"):
                visible, hidden = lead_guard.find_duplicates(
                    request.user, form.cleaned_data["contact_number"], form.requirement_obj)
                if visible or hidden:
                    duplicates = {"leads": visible, "hidden": hidden}
        if form.is_valid() and duplicates is None:
            try:
                with transaction.atomic():
                    if contact:
                        # Claim the contact atomically. Only one concurrent request can flip
                        # it to "converted"; the other gets 0 rows and is turned away.
                        claimed = (Contact.objects.filter(pk=contact.pk, is_deleted=False)
                                   .exclude(status=Contact.STATUS_CONVERTED)
                                   .update(status=Contact.STATUS_CONVERTED, updated_at=timezone.now()))
                        if not claimed or Lead.objects.filter(contact_id=contact.pk).exists():
                            raise _ContactAlreadyConverted()

                    lead = form.save(commit=False)
                    # Default: the sync is queued by post_save and delivered off-request by the drain (worker / thread), so a
                    # slow n8n can never hold this web worker. CRM_LEAD_SYNC_INLINE_CREATE=1 restores the old wait-for-n8n path.
                    if inline_sync:
                        lead._sync_dispatch = "inline"  # queued by post_save; delivered below via send_lead_to_n8n()
                    lead.created_by = request.user
                    lead.create_token = (form.cleaned_data.get("create_token") or "").strip() or None
                    lead.reference_by = (contact.reference_by if contact and contact.reference_by_id else request.user)
                    owner = form.cleaned_data.get("assigned_to_user") if admin else request.user
                    if admin and owner is None and contact and contact.current_assigned_to_id:
                        owner = contact.current_assigned_to
                    lead.assigned_to = owner
                    lead.original_assigned_to = owner
                    if contact:
                        lead.contact, lead.import_batch = contact, contact.import_batch
                    lead.save()
                    services.log_activity(request.user, "created", "Lead created" + (f" from contact #{contact.pk}" if contact else ""), lead=lead)
                    if owner:
                        AssignmentHistory.objects.create(
                            lead=lead, action=AssignmentHistory.ACTION_ASSIGN, to_user=owner, to_name=user_label(owner),
                            changed_by=request.user, changed_by_name=user_label(request.user), reason="Lead created")
                        services.log_activity(request.user, "assign", f"Assigned to {user_label(owner)}", lead=lead)
                    services.log_audit(request.user, "lead_created", f"{lead.display_id} created ({lead.customer_name})",
                                       {"reference_by": user_label(lead.reference_by), "assigned_to": user_label(owner)}, "lead", lead.pk)
                    if contact:
                        services.log_activity(request.user, "converted", f"Converted to lead {lead.display_id}", contact=contact)
                        services.log_audit(request.user, "contact_converted",
                                           f"Contact #{contact.pk} ({contact.name}) converted to {lead.display_id}",
                                           {"contact_id": contact.pk, "lead_id": lead.pk}, "contact", contact.pk)
            except _ContactAlreadyConverted:
                return _already_converted_response(request, contact)
            except IntegrityError:
                # Two simultaneous submits of the same form raced on the unique create_token: the other one won.
                winner = lead_guard.lead_for_token(form.cleaned_data.get("create_token"))
                if winner is None:
                    raise
                messages.info(request, f"Lead {winner.display_id} was already created from this form.")
                return redirect("lead_detail", lead_id=winner.pk)

            # Lead + contact conversion are committed. From here on nothing may undo them.
            synced = None
            if inline_sync:
                try:
                    synced, error_message = send_lead_to_n8n(lead)
                except Exception:  # send_lead_to_n8n() promises not to raise; belt and braces
                    logging.getLogger("crm.n8n").exception("Unexpected n8n error for lead %s", lead.pk)
                    synced = False
            # The Lead ID only exists now that the row is saved, so this is the
            # first place it can honestly be shown to the user.
            if synced is None:    # queued: no request waited for n8n
                messages.success(request, f"Lead {lead.display_id} created successfully; automation sync is pending and runs in the background."
                                 if not contact else f"{contact.name} converted to lead {lead.display_id}; "
                                                     "automation sync is pending and runs in the background.")
            elif synced:
                messages.success(request, f"Lead {lead.display_id} created successfully and automation started."
                                 if not contact else f"{contact.name} converted to lead {lead.display_id} and automation started.")
            else:
                messages.warning(request, f"Lead {lead.display_id} saved successfully, but automation sync is pending."
                                 if not contact else f"{contact.name} was converted to lead {lead.display_id}, "
                                                     "but automation sync is pending.")
            return redirect("lead_detail", lead_id=lead.pk)
    else:
        initial = {}
        if contact:
            initial = {
                "form_date": timezone.localdate(), "customer_name": contact.name, "contact_number": contact.phone,
                "work_profile": contact.work_profile, "income": contact.income, "requirement": contact.requirement,
                "loan_amount": contact.loan_amount, "email": contact.email, "city": contact.city,
                "source": contact.source, "assigned_to_user": contact.current_assigned_to_id,
            }
        elif request.GET.get("embed") == "1":
            initial = {"form_date": timezone.localdate()}      # quick add: one less thing to type on a phone
        form = LeadForm(initial=initial, is_admin=admin)

    return render(request, "leads/lead_form.html", {
        "form": form, "active_page": "add_lead", "from_contact": contact, "is_admin_view": admin,
        "duplicates": duplicates, "create_token": _create_token(form),
        **_requirement_ctx(form)})


@permission_required("leads_view", "leads_view_all")
def lead_edit(request, lead_id):
    """
    Edit Lead — same LeadForm as Add New Lead, used by both My Leads and All Leads.
    Every save queues a Google Sheet sync (crm/lead_sync.py) that UPDATES the existing
    row for this Lead ID; it never creates a second row.
    """
    lead = access.get_visible_lead_or_404(request.user, lead_id)
    if not access.can_edit_lead(request.user, lead):
        raise PermissionDenied("You can't edit this lead.")
    admin = access.can_assign_others(request.user, "lead")

    if request.method == "POST":
        old_status = lead.status
        form = LeadForm(request.POST, instance=lead, is_admin=admin)
        if form.is_valid():
            changed = [f for f in form.changed_data if f != "assigned_to_user"]
            # One transaction: the edit + an admin re-assignment queue ONE Google Sheet sync
            # event (same Lead ID -> the SAME Sheet row is updated), delivered after commit.
            with transaction.atomic():
                lead = form.save(commit=False)
                new_owner = form.cleaned_data.get("assigned_to_user") if admin else None
                sync_reasons = ["lead_edited"]
                if lead.status != old_status:
                    sync_reasons.append("status_changed")
                if "reference_by_name" in form.changed_data:
                    sync_reasons.append("reference_changed")
                if "assigned_to_name" in form.changed_data:
                    sync_reasons.append("assignment_changed")
                lead._sync_reason = ",".join(sync_reasons)
                lead.save()
                if admin and "assigned_to_user" in form.changed_data and new_owner != lead.assigned_to:
                    try:
                        services.assign_lead(lead, new_owner, request.user, action=AssignmentHistory.ACTION_REASSIGN,
                                             reason="Edited by admin")
                    except services.AssignmentError as exc:
                        messages.error(request, str(exc))
                if lead.status != old_status:
                    labels = dict(Lead.STATUS_CHOICES)
                    services.log_activity(request.user, "status", f"Status changed: {labels.get(old_status)} → {labels.get(lead.status)}", lead=lead)
                    services.log_audit(request.user, "lead_status_changed",
                                       f"{lead.display_id}: {labels.get(old_status)} → {labels.get(lead.status)}",
                                       {"from": old_status, "to": lead.status}, "lead", lead.pk)
                if changed:
                    services.log_activity(request.user, "edited", "Lead edited: " + ", ".join(sorted(changed)), lead=lead)
                    services.log_audit(request.user, "lead_edited", f"{lead.display_id} edited",
                                       {"fields": sorted(changed)}, "lead", lead.pk)
            messages.success(request, "Lead updated successfully.")
            return redirect("lead_detail", lead_id=lead.pk)
    else:
        form = LeadForm(instance=lead, is_admin=admin)

    return render(request, "leads/lead_form.html", {
        "form": form, "active_page": "add_lead", "mode": "edit", "lead": lead, "is_admin_view": admin,
        **_requirement_ctx(form, lead)})


@permission_required("leads_view", "leads_view_all")
def lead_delete(request, lead_id):
    """GET shows a confirmation page; the deletion only happens on a CSRF-protected POST."""
    lead = access.get_visible_lead_or_404(request.user, lead_id)
    if not access.can_delete_lead(request.user, lead):
        raise PermissionDenied("You can't delete this lead.")

    if request.method == "POST":
        customer_name, code = lead.customer_name, lead.display_id
        with transaction.atomic():  # real DELETE + audit commit together; the audit row outlives the lead
            contact_id, batch_id = lead.contact_id, lead.import_batch_id
            lead.delete()
            services.log_audit(request.user, "lead_deleted", f"{code} permanently deleted ({customer_name})",
                               {"lead_id": lead_id, "display_id": code, "customer_name": customer_name,
                                "contact_id": contact_id, "import_batch_id": batch_id}, "lead", lead_id)
        messages.success(request, f"Lead for {customer_name} was deleted.")
        return redirect(_lead_home(request.user))

    return render(request, "leads/lead_confirm_delete.html", {"lead": lead, "active_page": "add_lead"})


@permission_required("leads_view", "leads_view_all")
def lead_detail(request, lead_id):
    lead = access.get_visible_lead_or_404(request.user, lead_id)
    items = services.lead_checklist(lead)
    summary = services.checklist_summary(items)
    attached_ids = {i["type"].pk for i in items}
    extra_types = services.active_doc_types().filter(is_default=False).exclude(pk__in=attached_ids)
    can_transfer = access.can_transfer_lead(request.user, lead)
    ctx = {
        "lead": lead, "items": items, "summary": summary, "extra_types": extra_types,
        # timeline / assignment history / checklist history are NOT loaded here: they are fetched on demand when the
        # person opens the panel (lead_lazy_panel below), which saves three queries + their rendering per page view.
        "can_edit": access.can_edit_lead(request.user, lead),
        "can_delete": access.can_delete_lead(request.user, lead),
        "can_transfer": can_transfer,
        "transfer_form": TransferForm() if can_transfer else None,
        "transfer_targets": services.active_staff().exclude(pk=lead.assigned_to_id) if can_transfer else [],
        "active_page": "all_leads" if access.is_admin(request.user) else "my_leads",
        "is_admin_view": access.is_admin(request.user),
        "interest_choices": Lead.INTEREST_CHOICES,
        "status_choices": Lead.STATUS_CHOICES,
        "extra_items": requirement_catalog.detail_items(lead.extra_data),
    }
    return render(request, "leads/lead_detail.html", ctx)


_LEAD_PANELS = {
    "timeline": ("partials/lazy/lead_timeline.html", lambda lead: lead.activities.all().order_by("-created_at", "-id")),
    "assignments": ("partials/lazy/lead_assignments.html", lambda lead: lead.assignment_history.all().order_by("-created_at", "-id")),
    "doc_history": ("partials/lazy/lead_doc_history.html", lambda lead: lead.document_history.all().order_by("-created_at", "-id")),
}


@permission_required("leads_view", "leads_view_all")
def lead_lazy_panel(request, lead_id, panel):
    """HTML fragment for one secondary panel of the lead page. Same authorisation as lead_detail (404 if not visible)."""
    if panel not in _LEAD_PANELS:
        raise Http404("Unknown panel")
    lead = access.get_visible_lead_or_404(request.user, lead_id)
    template, rows = _LEAD_PANELS[panel]
    page = filters.paginate(request, rows(lead))          # 10 rows per fragment page; the panel's pager re-fetches this URL with ?page=N
    resp = render(request, template, {"rows": list(page.object_list), "page": page, "lead": lead})
    resp["Cache-Control"] = "private, no-store"
    return resp


@permission_required("followups_complete")
@require_POST
def followup_complete(request, kind, pk):
    """
    Mark Done from the dashboard / Follow-ups page (the detail pages use lead_action / contact_action, which call
    the same ``fu_rules.complete``). POST only (CSRF middleware applies), login + active account required, the
    record must be visible to the user AND editable by them (a not-visible record is a 404, a visible but
    read-only one a 403), and the completion itself is one atomic conditional update.
    """
    if kind == "lead":
        obj = access.get_visible_lead_or_404(request.user, pk)
        if not access.can_edit_lead(request.user, obj):
            raise PermissionDenied("You can't change this lead.")
    elif kind == "contact":
        obj = access.get_visible_contact_or_404(request.user, pk)
        if not access.can_edit_contact(request.user, obj):
            raise PermissionDenied("You can't change this contact.")
    else:
        raise Http404("Unknown record type")
    fu_rules.flash(request, fu_rules.complete(obj, request.user))
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect("followups")


@permission_required("leads_view", "leads_view_all")
def lead_action(request, lead_id):
    """All small POST actions on a lead (transfer, checklist, follow-up, call log, status)."""
    if request.method != "POST":
        return redirect("lead_detail", lead_id=lead_id)
    lead = access.get_visible_lead_or_404(request.user, lead_id)
    user, action = request.user, request.POST.get("action")
    back = redirect("lead_detail", lead_id=lead.pk)

    if action == "transfer":
        if not access.can_transfer_lead(user, lead):
            raise PermissionDenied("You can't transfer this lead.")
        form = TransferForm(request.POST)
        if form.is_valid():
            try:
                services.transfer_lead(lead, form.cleaned_data["to_user"], user, form.cleaned_data["reason"])
                messages.success(request, f"Lead transferred to {user_label(form.cleaned_data['to_user'])}. Reference By is unchanged.")
                # the sender may lose access; go somewhere safe
                if not access.visible_leads(user).filter(pk=lead.pk).exists():
                    return redirect(_lead_home(user))
            except services.AssignmentError as exc:
                messages.error(request, str(exc))
        else:
            messages.error(request, "Choose a staff member to transfer to.")
        return back

    if not access.can_edit_lead(user, lead):
        raise PermissionDenied("You can't change this lead.")

    if action == "checklist":
        wanted = {int(i) for i in request.POST.getlist("docs") if i.isdigit()}
        changes = services.save_lead_checklist(lead, wanted, user)
        messages.success(request, "Checklist updated." if changes else "No checklist changes.")
    elif action == "add_doc":
        dt = services.active_doc_types().filter(pk=request.POST.get("doc_type") or 0, is_default=False).first()
        if dt:
            services.attach_extra_document(lead, dt, user)
            messages.success(request, f"{dt.name} added to this lead's checklist.")
    elif action == "followup":
        import datetime as _dt

        raw_date, raw_time = request.POST.get("next_followup_date", ""), request.POST.get("next_followup_time", "")
        try:
            date = parse_ddmmyyyy(raw_date, required=False)
            time = _dt.time.fromisoformat(raw_time) if raw_time else None
        except ValueError:
            messages.error(request, "Enter a valid follow-up date (DD/MM/YYYY) and time.")
            return back
        # Saving notes alone (same date/time) must not reopen a completed follow-up; a changed date/time does.
        fu_rules.apply_schedule(lead, date, time)
        lead.followup_notes = request.POST.get("followup_notes", "")[:1000]
        lead._sync_reason = "followup_changed"
        lead.save(update_fields=["next_followup_date", "next_followup_time", "followup_notes", "followup_status", "updated_at"])
        services.log_activity(user, "followup", f"Follow-up scheduled for {date:%d/%m/%Y}" if date else "Follow-up cleared", lead=lead)
        messages.success(request, "Follow-up saved.")
    elif action == "followup_done":
        if not access.has_perm(user, "followups_complete"):
            raise PermissionDenied("You don't have permission to complete follow-ups.")
        fu_rules.flash(request, fu_rules.complete(lead, user))
    elif action == "log_call":
        lead.last_contacted = timezone.now()
        interest = request.POST.get("interest", "")
        if interest in ("interested", "not_interested"):
            lead.interest = interest
        lead.save(update_fields=["last_contacted", "interest", "updated_at"])
        note = request.POST.get("note", "").strip()[:300]
        services.log_activity(user, "call", "Call completed" + (f" — {note}" if note else "") +
                              (f" ({dict(Lead.INTEREST_CHOICES).get(lead.interest)})" if lead.interest else ""), lead=lead)
        messages.success(request, "Call logged.")
    elif action == "status":
        new = request.POST.get("status")
        if new in dict(Lead.STATUS_CHOICES) and new != lead.status:
            labels = dict(Lead.STATUS_CHOICES)
            old = lead.status
            lead.status = new
            lead._sync_reason = "status_changed"
            lead.save(update_fields=["status", "updated_at"])
            services.log_activity(user, "status", f"Status changed: {labels[old]} → {labels[new]}", lead=lead)
            services.log_audit(user, "lead_status_changed", f"{lead.display_id}: {labels[old]} → {labels[new]}",
                               {"from": old, "to": new}, "lead", lead.pk)
            messages.success(request, "Status updated.")
    return back


# =========================================================
# REPORTS
# =========================================================


@permission_required("analytics_view")
def reports(request):
    leads = Lead.objects.all()
    counts = dict(leads.values_list("status").annotate(c=Count("id")).values_list("status", "c"))
    by_status = [{"label": label, "value": counts.get(key, 0)} for key, label in Lead.STATUS_CHOICES]
    return render(request, "reports.html", {"by_status": by_status, "total": leads.count(), "active_page": "reports"})
