"""Platform Management console (/platform/). EVERY view is platform_owner_required: a non-owner gets 404, server-side."""
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from . import services
from .access import WORKSPACE_SESSION_KEY, is_platform_owner
from .audit import platform_audit
from .decorators import platform_owner_required
from .owner_security import reauth_required
from .forms import OrganizationForm, OrgAdminAddForm, PackageForm, SubscriptionForm, WizardForm
from .models import (Organization, OrganizationApiKey, OrganizationMembership, OrganizationSubscription, Package, PlatformAuditLog,
                     PlatformSetting, PLATFORM_SETTING_DEFAULTS, STATUS_ACTIVE, STATUS_ARCHIVED, STATUS_SUSPENDED, get_platform_setting)
from .packages import active_user_count, current_subscription

User = get_user_model()
from crm.filters import PAGE_SIZE   # the single, backend-enforced page size (10) shared with every CRM listing
ORG_SORTS = {"name": "name", "-name": "-name", "created": "created_at", "-created": "-created_at", "status": "status",
             "users": "n_users", "-users": "-n_users"}


def _ctx(request, active, **extra):
    in_ws = WORKSPACE_SESSION_KEY in request.session           # the key contains a dot, so templates cannot read it directly
    return {"pf_active": active, "workspace": request.organization if in_ws else None, **extra}


SESSION_POLICY_LIMITS = {"owner_idle_timeout_minutes": (5, 120), "owner_session_max_hours": (1, 24), "owner_reauth_minutes": (1, 60)}


def _page(request, qs):
    return Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page"))


def _qs_without_page(request):
    q = request.GET.copy()
    q.pop("page", None)
    return q.urlencode()


# ------------------------------------------------------------------ overview
@platform_owner_required
def overview(request):
    orgs = Organization.objects.all()
    soon = timezone.localdate() + timezone.timedelta(days=14)
    expiring = (OrganizationSubscription.objects.select_related("organization", "package")
                .filter(status__in=["active", "trial"], expiry_date__isnull=False, expiry_date__lte=soon,
                        organization__status=STATUS_ACTIVE).order_by("expiry_date")[:5])
    return render(request, "platform/overview.html", _ctx(
        request, "overview", total_orgs=orgs.count(), active_orgs=orgs.filter(status=STATUS_ACTIVE).count(),
        suspended_orgs=orgs.filter(status=STATUS_SUSPENDED).count(), archived_orgs=orgs.filter(status=STATUS_ARCHIVED).count(),
        total_users=OrganizationMembership.objects.filter(is_active=True, organization__status=STATUS_ACTIVE).count(),
        expiring=expiring, recent=PlatformAuditLog.objects.select_related("actor", "organization")[:10]))


# ------------------------------------------------------------------ organisations
def _org_rows(page):
    for org in page:
        org.sub = current_subscription(org.pk)
    return page


@platform_owner_required
def organisations(request):
    qs = Organization.objects.annotate(
        n_users=Count("memberships", distinct=True),
        n_active=Count("memberships", filter=Q(memberships__is_active=True), distinct=True))
    q = request.GET.get("q", "").strip()
    status = request.GET.get("status", "")
    pkg = request.GET.get("package", "")
    industry = request.GET.get("industry", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(org_code__icontains=q) | Q(email__icontains=q) | Q(contact_person__icontains=q)
                       | Q(phone__icontains=q) | Q(slug__icontains=q))
    if status in (STATUS_ACTIVE, STATUS_SUSPENDED, STATUS_ARCHIVED):
        qs = qs.filter(status=status)
    if pkg:
        today = timezone.localdate()
        qs = qs.filter(subscriptions__package__code=pkg, subscriptions__status__in=["active", "trial"],
                       subscriptions__start_date__lte=today).distinct()
    if industry:
        qs = qs.filter(industry__icontains=industry)
    sort = request.GET.get("sort", "-created")
    qs = qs.order_by(ORG_SORTS.get(sort, "-created_at"), "pk")
    page = _org_rows(_page(request, qs))
    return render(request, "platform/organisations.html", _ctx(
        request, "organisations", page=page, q=q, status=status, pkg=pkg, industry=industry, sort=sort,
        packages=Package.objects.all(), qs=_qs_without_page(request), filtered=bool(q or status or pkg or industry)))


@platform_owner_required
@reauth_required
def organisation_create(request):
    initial = {"package": Package.objects.filter(code=get_platform_setting("default_package")).first(),
               "duration_days": int(get_platform_setting("default_trial_days") or 365)}
    form = WizardForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        result = services.create_organization(request, form.cleaned_data)
        messages.success(request, f"Organisation {result['org'].name} created and ready to use.")
        # The temporary password / API key are rendered straight into THIS response: they are never written to the session,
        # the database or a log, and a reload shows nothing (the browser asks before re-posting).
        return _detail_response(request, result["org"], onboarding={
            "username": result["admin"].username, "password": result["password"], "api_key": result["api_key"], "emailed": result["emailed"]})
    order = [("name", "slug", "lead_prefix", "contact_person", "email", "phone", "address", "industry"),
             ("admin_username", "admin_email", "admin_first_name", "admin_last_name"),
             ("package", "sub_status", "start_date", "duration_days", "user_limit"),
             ("company_name", "generate_api_key", "send_onboarding_email")]
    step_with_errors = 1
    for i, names in enumerate(order, 1):
        if any(n in form.errors for n in names):
            step_with_errors = i
            break
    steps = [{"number": i, "fields": [form[n] for n in names]} for i, names in enumerate(order, 1)]   # each field is rendered exactly once
    return render(request, "platform/organisation_wizard.html", _ctx(
        request, "organisations", form=form, steps=steps, start_step=step_with_errors, email_ready=services.email_is_configured()))


def _detail_response(request, org, onboarding=None):
    from crm.models import Contact, Lead

    sub = current_subscription(org.pk)
    members = OrganizationMembership.objects.filter(organization=org)
    return render(request, "platform/organisation_detail.html", _ctx(
        request, "organisations", org=org, sub=sub, onboarding=onboarding,
        n_users=members.count(), n_active=members.filter(is_active=True).count(), n_admins=members.filter(is_active=True, org_role="admin").count(),
        n_leads=Lead.all_orgs.filter(organization=org).count(), n_contacts=Contact.all_orgs.filter(organization=org, is_deleted=False).count(),
        history=OrganizationSubscription.objects.select_related("package").filter(organization=org)[:10],
        activity=PlatformAuditLog.objects.select_related("actor").filter(organization=org)[:10],
        keys=OrganizationApiKey.objects.filter(organization=org, revoked_at__isnull=True)))


@platform_owner_required
def organisation_detail(request, org_id):
    return _detail_response(request, get_object_or_404(Organization, pk=org_id))


@platform_owner_required
@reauth_required
def organisation_edit(request, org_id):
    org = get_object_or_404(Organization, pk=org_id)
    form = OrganizationForm(request.POST or None, request.FILES or None, instance=org)
    if request.method == "POST" and form.is_valid():
        form.save()
        platform_audit(request, "org_edited", organization=org, detail="Details updated: " + ", ".join(form.changed_data))
        messages.success(request, "Organisation updated.")
        return redirect("platform:organisation_detail", org_id=org.pk)
    return render(request, "platform/organisation_form.html", _ctx(request, "organisations", form=form, org=org))


@platform_owner_required
@require_POST
@reauth_required
def organisation_status(request, org_id, action):
    org = get_object_or_404(Organization, pk=org_id)
    target = {"activate": STATUS_ACTIVE, "suspend": STATUS_SUSPENDED, "archive": STATUS_ARCHIVED}.get(action)
    if target is None:
        raise Http404()
    if target == org.status:
        messages.info(request, f"{org.name} is already {org.get_status_display().lower()}.")
    else:
        services.set_status(request, org, target, request.POST.get("reason", ""))
        messages.success(request, f"{org.name} is now {org.get_status_display().lower()}." +
                         (" Its data is kept and can be restored by activating it again." if target == STATUS_ARCHIVED else ""))
    nxt = request.POST.get("next", "")
    if nxt.startswith("/") and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(nxt)
    return redirect("platform:organisation_detail", org_id=org.pk)


@platform_owner_required
@reauth_required
def organisation_subscription(request, org_id):
    org = get_object_or_404(Organization, pk=org_id)
    cur = current_subscription(org.pk)
    initial = {"package": cur.package if cur else None, "user_limit": cur.user_limit if cur else 5, "start_date": timezone.localdate()}
    form = SubscriptionForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        services.assign_subscription(request, org, form)
        messages.success(request, "Package assigned.")
        return redirect("platform:organisation_detail", org_id=org.pk)
    return render(request, "platform/subscription_form.html", _ctx(request, "organisations", form=form, org=org, current=cur,
                                                                   used=active_user_count(org.pk)))


@platform_owner_required
@reauth_required
def organisation_users(request, org_id):
    org = get_object_or_404(Organization, pk=org_id)
    form = OrgAdminAddForm(request.POST or None)
    created = None
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        user, password = services.create_org_admin(org, d["username"], d["email"], d["first_name"], d.get("last_name", ""))
        platform_audit(request, "org_admin_added", organization=org, detail=f"{user.username}")
        created = {"username": user.username, "password": password}
        form = OrgAdminAddForm()
    rows = OrganizationMembership.objects.select_related("user", "user__staff_profile").filter(organization=org).order_by("-is_active", "-org_role", "user__username")
    return render(request, "platform/organisation_users.html", _ctx(request, "organisations", org=org, page=_page(request, rows),
                                                                    form=form, created=created, qs=_qs_without_page(request)))


@platform_owner_required
@require_POST
@reauth_required
def membership_action(request, membership_id, action):
    m = get_object_or_404(OrganizationMembership.objects.select_related("organization", "user"), pk=membership_id)
    from .models import PlatformOwner
    if PlatformOwner.objects.filter(user=m.user, is_active=True).exists():
        messages.error(request, "The platform owner's account cannot be changed here.")
    elif action == "toggle_admin":
        m.org_role = "member" if m.org_role == "admin" else "admin"
        m.save(update_fields=["org_role"])
        platform_audit(request, "org_role_changed", organization=m.organization, detail=f"{m.user.username} -> {m.org_role}")
    elif action == "toggle_active":
        m.is_active = not m.is_active
        m.save(update_fields=["is_active"])
        platform_audit(request, "org_user_toggled", organization=m.organization, detail=f"{m.user.username} active={m.is_active}")
    else:
        raise Http404()
    return redirect("platform:organisation_users", org_id=m.organization_id)


# ------------------------------------------------------------------ cross-organisation lists
@platform_owner_required
def users(request):
    qs = OrganizationMembership.objects.select_related("user", "organization")
    q, org_id, role = request.GET.get("q", "").strip(), request.GET.get("org", ""), request.GET.get("role", "")
    if q:
        qs = qs.filter(Q(user__username__icontains=q) | Q(user__email__icontains=q) | Q(user__first_name__icontains=q))
    if org_id.isdigit():
        qs = qs.filter(organization_id=int(org_id))
    if role in ("admin", "member"):
        qs = qs.filter(org_role=role)
    return render(request, "platform/users.html", _ctx(request, "users", page=_page(request, qs.order_by("organization__name", "user__username")),
                                                       orgs=Organization.objects.all(), q=q, org_id=org_id, role=role, qs=_qs_without_page(request)))


@platform_owner_required
def subscriptions(request):
    qs = OrganizationSubscription.objects.select_related("organization", "package")
    status, org_id = request.GET.get("status", ""), request.GET.get("org", "")
    if status:
        qs = qs.filter(status=status)
    if org_id.isdigit():
        qs = qs.filter(organization_id=int(org_id))
    return render(request, "platform/subscriptions.html", _ctx(request, "subscriptions", page=_page(request, qs), orgs=Organization.objects.all(),
                                                               status=status, org_id=org_id, qs=_qs_without_page(request), today=timezone.localdate()))


@platform_owner_required
def packages(request):
    pkgs = Package.objects.annotate(n_orgs=Count("subscriptions", filter=Q(subscriptions__status__in=["active", "trial"]), distinct=True))
    return render(request, "platform/packages.html", _ctx(request, "packages", page=_page(request, pkgs.order_by("name", "pk")), qs=_qs_without_page(request)))


@platform_owner_required
@reauth_required
def package_edit(request, package_id=None):
    pkg = get_object_or_404(Package, pk=package_id) if package_id else None
    form = PackageForm(request.POST or None, instance=pkg)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        platform_audit(request, "package_saved", detail=f"{saved.code}: {', '.join(saved.products)}")
        messages.success(request, "Package saved.")
        return redirect("platform:packages")
    return render(request, "platform/package_form.html", _ctx(request, "packages", form=form, pkg=pkg))


@platform_owner_required
def payments(request):
    """Billing state per organisation, derived from subscriptions. No payment gateway is connected in this phase."""
    qs = OrganizationSubscription.objects.select_related("organization", "package").filter(status__in=["active", "trial", "expired"])
    return render(request, "platform/payments.html", _ctx(request, "payments", page=_page(request, qs.order_by("expiry_date", "pk")),
                                                          qs=_qs_without_page(request), today=timezone.localdate()))


@platform_owner_required
def activity(request):
    qs = PlatformAuditLog.objects.select_related("actor", "organization")
    action, org_id, q = request.GET.get("action", ""), request.GET.get("org", ""), request.GET.get("q", "").strip()
    if action:
        qs = qs.filter(action=action)
    if org_id.isdigit():
        qs = qs.filter(organization_id=int(org_id))
    if q:
        qs = qs.filter(Q(detail__icontains=q) | Q(actor__username__icontains=q))
    actions = PlatformAuditLog.objects.order_by().values_list("action", flat=True).distinct()
    return render(request, "platform/activity.html", _ctx(request, "activity", page=_page(request, qs), orgs=Organization.objects.all(),
                                                          actions=sorted(actions), action=action, org_id=org_id, q=q, qs=_qs_without_page(request)))


@platform_owner_required
@reauth_required
def global_settings(request):
    if request.method == "POST":
        changed = []
        for key in PLATFORM_SETTING_DEFAULTS:
            if key in request.POST or key == "send_onboarding_email":
                value = request.POST.get(key, "0" if key == "send_onboarding_email" else "").strip()
                if key == "send_onboarding_email":
                    value = "1" if request.POST.get(key) else "0"
                if key == "default_trial_days" and not (value.isdigit() and 1 <= int(value) <= 3650):
                    messages.error(request, "Default subscription length must be 1-3650 days.")
                    return redirect("platform:settings")
                if key in SESSION_POLICY_LIMITS and value:
                    lo, hi = SESSION_POLICY_LIMITS[key]
                    if not (value.isdigit() and lo <= int(value) <= hi):
                        messages.error(request, f"{PLATFORM_SETTING_DEFAULTS[key][1]}: enter a whole number from {lo} to {hi}.")
                        return redirect("platform:settings")
                if key == "default_package" and value and not Package.objects.filter(code=value, is_active=True).exists():
                    messages.error(request, "Unknown default package.")
                    return redirect("platform:settings")
                if get_platform_setting(key) != value:
                    PlatformSetting.objects.update_or_create(key=key, defaults={"value": value})
                    changed.append(key)
        if changed:
            platform_audit(request, "platform_settings_changed", detail=", ".join(changed))
        messages.success(request, "Settings saved.")
        return redirect("platform:settings")
    rows = [{"key": k, "label": v[1], "value": get_platform_setting(k)} for k, v in PLATFORM_SETTING_DEFAULTS.items()]
    return render(request, "platform/settings.html", _ctx(request, "settings", rows=rows, packages=Package.objects.filter(is_active=True),
                                                          email_ready=services.email_is_configured()))


# ------------------------------------------------------------------ audited workspace switching
@platform_owner_required
@require_POST
def switch_workspace(request, org_id):
    """Open an organisation's workspace for support. Audited. Only a platform owner reaches this view and the session value it
    sets is honoured by the middleware only for platform owners."""
    org = get_object_or_404(Organization.objects.exclude(status=STATUS_ARCHIVED), pk=org_id)
    request.session[WORKSPACE_SESSION_KEY] = org.pk
    platform_audit(request, "workspace_open", organization=org, detail=f"Opened workspace of {org.name} ({org.org_code})")
    messages.info(request, f"You are now inside {org.name}'s workspace (support mode). Actions are audited.")
    return redirect("/")


@platform_owner_required
@require_POST
def exit_workspace(request):
    org_id = request.session.pop(WORKSPACE_SESSION_KEY, None)
    org = Organization.objects.filter(pk=org_id).first() if org_id else None
    platform_audit(request, "workspace_close", organization=org, detail="Left organisation workspace")
    return redirect("platform:overview")


# ------------------------------------------------------------------ logos (organisation-checked, never a public media URL)
def org_logo(request, org_id):
    from .access import active_membership
    if not request.user.is_authenticated:
        raise Http404()
    m = active_membership(request.user)
    if not (is_platform_owner(request.user) or (m is not None and m.organization_id == org_id)):
        raise Http404()
    org = get_object_or_404(Organization, pk=org_id)
    if not org.logo:
        raise Http404()
    # the stored name must be this organisation's own: legacy "org_logos/..." (existing uploads) or "org-logos/<its slug>/..."
    name = org.logo.name
    if not (name.startswith("org_logos/") or name.startswith(f"org-logos/{org.slug}/")) or ".." in name:
        raise Http404()
    return FileResponse(org.logo.open("rb"))
