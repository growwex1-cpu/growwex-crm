"""Platform operations (organisation lifecycle). Every function here is called only from platform_owner_required views."""
import logging
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .org_seed import seed_organisation
from .apikeys import issue_key
from .audit import platform_audit
from .context import organization_context, platform_scope
from .models import (Organization, OrganizationMembership, OrganizationSubscription, STATUS_ACTIVE, STATUS_ARCHIVED, STATUS_SUSPENDED,
                     get_platform_setting)

log = logging.getLogger("tenancy")
User = get_user_model()


def email_is_configured():
    backend = getattr(settings, "EMAIL_BACKEND", "")
    return not any(x in backend for x in ("console", "locmem", "dummy", "filebased"))


def temp_password():
    return secrets.token_urlsafe(9)


def create_org_admin(org, username, email, first_name, last_name=""):
    """Create a user INSIDE ``org`` (membership is created by the context signal) with the Admin role. Returns (user, password)."""
    from crm import rbac
    from crm.models import StaffProfile

    password = temp_password()
    with organization_context(org):
        user = User.objects.create_user(username=username, email=email, password=password, first_name=first_name, last_name=last_name)
        profile, _ = StaffProfile.objects.get_or_create(user=user)
        profile.status = StaffProfile.STATUS_ACTIVE
        profile.save()
        role = rbac.role_for_choice("admin")
        if role is not None:
            rbac.apply_role(user, role)
    OrganizationMembership.objects.filter(user=user, organization=org).update(org_role="admin", is_active=True)
    return user, password


@transaction.atomic
def create_organization(request, data):
    """The creation wizard. Returns a dict with the org, the admin credentials (shown ONCE) and the optional API key."""
    from crm import rbac
    from crm.models import Setting

    with platform_scope():
        org = Organization.objects.create(
            name=data["name"], slug=data["slug"], lead_prefix=data["lead_prefix"], contact_person=data.get("contact_person", ""),
            email=data.get("email", ""), phone=data.get("phone", ""), address=data.get("address", ""), industry=data.get("industry", ""))
    rbac.ensure_default_roles(org)
    seed_organisation(org)
    user, password = create_org_admin(org, data["admin_username"], data["admin_email"], data["admin_first_name"],
                                      data.get("admin_last_name", ""))
    pkg = data["package"]
    start = data["start_date"]
    sub = OrganizationSubscription.objects.create(
        organization=org, package=pkg, status=data["sub_status"], start_date=start,
        expiry_date=start + timezone.timedelta(days=data["duration_days"]), user_limit=data["user_limit"],
        created_by=request.user)
    with organization_context(org):
        Setting.objects.update_or_create(key="company_name", defaults={"value": data.get("company_name") or org.name})
    api_key = issue_key(org) if data.get("generate_api_key") else ""
    platform_audit(request, "org_created", organization=org,
                   detail=f"{org.name} ({org.org_code}); package {pkg.code}; first admin {user.username}")
    emailed = False
    if data.get("send_onboarding_email") and get_platform_setting("send_onboarding_email") == "1" and email_is_configured():
        emailed = _send_onboarding(org, user, password)
        if emailed:
            Organization.objects.filter(pk=org.pk).update(onboarding_email_sent_at=timezone.now())
    return {"org": org, "admin": user, "password": password, "api_key": api_key, "emailed": emailed, "subscription": sub}


def _send_onboarding(org, user, password):
    support = get_platform_setting("platform_support_email")
    body = (f"Hello {user.first_name or user.username},\n\nYour Growwex workspace for {org.name} is ready.\n\n"
            f"Username: {user.username}\nTemporary password: {password}\n\nPlease sign in and change your password straight away."
            + (f"\n\nNeed help? {support}" if support else "") + "\n")
    try:
        send_mail(f"Your {org.name} workspace on Growwex", body, settings.DEFAULT_FROM_EMAIL, [user.email], fail_silently=False)
        return True
    except Exception:  # noqa: BLE001 - creation must not fail because e-mail did
        log.exception("onboarding e-mail failed for org %s", org.pk)
        return False


def set_status(request, org, new_status, reason=""):
    old = org.status
    org.status = new_status
    org.suspended_reason = reason[:240] if new_status == STATUS_SUSPENDED else ""
    org.archived_at = timezone.now() if new_status == STATUS_ARCHIVED else None
    org.save(update_fields=["status", "suspended_reason", "archived_at"])
    action = {STATUS_ACTIVE: "org_activated", STATUS_SUSPENDED: "org_suspended", STATUS_ARCHIVED: "org_archived"}[new_status]
    platform_audit(request, action, organization=org, detail=f"{old} -> {new_status}" + (f"; {reason}" if reason else ""))
    return org


def assign_subscription(request, org, form):
    """Ends the current live subscription (status cancelled) and records the new assignment: history is kept."""
    OrganizationSubscription.objects.filter(organization=org, status__in=["active", "trial"]).update(status="cancelled")
    sub = form.save(commit=False)
    sub.organization, sub.created_by = org, request.user
    sub.save()
    platform_audit(request, "subscription_assigned", organization=org,
                   detail=f"{sub.package.code} {sub.status} {sub.start_date}..{sub.expiry_date or 'open'} limit {sub.user_limit}")
    return sub
