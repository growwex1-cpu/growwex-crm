"""Authorisation primitives. Platform power comes ONLY from the PlatformOwner table, never from is_superuser."""
from .models import PlatformOwner, OrganizationMembership

WORKSPACE_SESSION_KEY = "tenancy.workspace_org_id"


def is_platform_owner(user):
    if user is None or not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    return PlatformOwner.objects.filter(user_id=user.pk, is_active=True).exists()


def active_membership(user):
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    return (OrganizationMembership.objects.select_related("organization")
            .filter(user_id=user.pk, is_active=True).first())


def is_org_admin(user, organization_id=None):
    m = active_membership(user)
    if m is None or m.org_role != "admin":
        return False
    return organization_id is None or m.organization_id == organization_id


def org_users(org=None):
    """Users belonging to the current (or given) organisation, via memberships. The ONLY way to list users."""
    from django.contrib.auth import get_user_model
    from .context import get_current_org_id, TenantContextMissing

    from .managers import tenancy_mode
    from .context import is_platform_scope

    org_id = getattr(org, "pk", org) or get_current_org_id()
    if org_id is None:
        if tenancy_mode() == "enforce" and not is_platform_scope():
            raise TenantContextMissing("org_users() requires an organisation context")
        return get_user_model()._default_manager.all()      # off/shadow: legacy behaviour, no context to scope by
    return get_user_model()._default_manager.filter(
        org_memberships__organization_id=org_id, org_memberships__is_active=True)


def org_groups(org=None):
    """Django Groups owned by an organisation (Role.group), never the global group list."""
    from django.contrib.auth.models import Group
    from .context import get_current_org_id, TenantContextMissing
    from crm.models import Role

    org_id = getattr(org, "pk", org) or get_current_org_id()
    if org_id is None:
        raise TenantContextMissing("org_groups() requires an organisation context")
    return Group.objects.filter(pk__in=Role.all_orgs.filter(organization_id=org_id).values("group_id"))


def identity(user):
    """(membership, is_platform_owner) in ONE query for the normal case (a user with a membership)."""
    from django.db.models import Exists, OuterRef

    if user is None or not getattr(user, "is_authenticated", False):
        return None, False
    m = (OrganizationMembership.objects.select_related("organization")
         .annotate(_owner=Exists(PlatformOwner.objects.filter(user_id=OuterRef("user_id"), is_active=True)))
         .filter(user_id=user.pk, is_active=True).first())
    if m is not None:
        return m, bool(m._owner) and user.is_active
    return None, is_platform_owner(user)
