"""
Exclusive Super Admin.

There is exactly ONE Super Admin: the existing owner account (the Django superuser that already exists). The set of Super Admins can
never GROW through the application, and the owner cannot be demoted, un-staffed or deleted through it either:

  * the Super Admin role is never offered, never assignable, and a forged POST that names it is rejected with 403;
  * rbac.apply_role() refuses to grant or remove it;
  * a database-level guard on User saves (pre_save) refuses to turn on is_superuser / is_staff for anybody else, refuses to turn
    is_superuser off for the owner, and (pre_delete) refuses to delete a Super Admin: this also covers the Django admin, forms,
    scripts and any future code path that calls User.save();
  * the only way to appoint a Super Admin is when NONE is active (a fresh install or a lock-out recovery) from the server shell
    (createsuperuser / create_initial_superuser / promote_super_admin).

Nothing is hard-coded: the owner is whoever already holds the Django superuser flag. Existing data is never changed by this module:
if an install already has several superusers, they keep working (nothing is downgraded); `show_super_admins` lists them.
EXCLUSIVE_SUPER_ADMIN=0 (environment) switches the guard off. It is also off in the legacy test settings, which create superusers freely.
"""
import contextvars
import logging
from contextlib import contextmanager

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models.signals import m2m_changed, pre_delete, pre_save

log = logging.getLogger("crm.super_admin")
_allow = contextvars.ContextVar("allow_super_admin_change", default=False)
MESSAGE = "The Super Admin role cannot be granted, changed or removed here. There is exactly one Super Admin."


class SuperAdminProtected(PermissionDenied):
    """Raised for any attempt to create, grant, remove or delete Super Admin access outside the allowed bootstrap/recovery path."""


def exclusive_enabled():
    return bool(getattr(settings, "EXCLUSIVE_SUPER_ADMIN", True))


@contextmanager
def allow_super_admin_change():
    """Server-shell bootstrap / recovery only (management commands). Never used by a view, form or API."""
    token = _allow.set(True)
    try:
        yield
    finally:
        _allow.reset(token)


def allowed():
    return _allow.get()


def active_superusers(exclude_pk=None):
    qs = get_user_model()._default_manager.filter(is_superuser=True, is_active=True)
    return qs.exclude(pk=exclude_pk) if exclude_pk else qs


def has_active_super_admin(exclude_pk=None):
    return active_superusers(exclude_pk).exists()


def may_appoint_super_admin():
    """True only while nobody is an active Super Admin (fresh install / recovery) or inside the explicit shell bootstrap context."""
    return allowed() or not has_active_super_admin()


def deny(reason, user=None, actor=None):
    log.warning("super admin guard: %s (user_id=%s)", reason, getattr(user, "pk", None))
    raise SuperAdminProtected(MESSAGE)


def check_role_change(target, role):
    """Called by rbac.apply_role() before anything is written."""
    from . import permissions as catalog

    if not exclusive_enabled() or allowed():
        return
    is_super_role = role.key == catalog.SUPER_ADMIN
    if is_super_role and not target.is_superuser and has_active_super_admin():
        deny("attempt to grant the Super Admin role", target)
    if target.is_superuser and not is_super_role:
        deny("attempt to remove the Super Admin role", target)


def forged_super_admin_request(posted_role, target=None):
    """True when a POST names the Super Admin role for an account that does not already hold it (the dropdown never offers it)."""
    from . import permissions as catalog

    if not exclusive_enabled():
        return False
    if str(posted_role or "").strip() != catalog.SUPER_ADMIN:
        return False
    return not (target is not None and target.is_superuser)


def reject_forged(request, target=None):
    """
    View helper: if the POST names the Super Admin role for an account that doesn't already hold it, audit the attempt and answer 403.
    The dropdown never offers the role, so this can only be a crafted request.
    """
    if forged_super_admin_request(request.POST.get("role"), target):
        from . import services

        services.log_audit(request.user, "super_admin_grant_denied", "Blocked an attempt to grant the Super Admin role",
                           {"via": "forged_post"}, "user", getattr(target, "pk", None))
        deny("forged POST naming the Super Admin role", target, request.user)


def _before_user_save(sender, instance, raw=False, **kwargs):
    if raw or not exclusive_enabled() or allowed():
        return
    User = sender
    if instance.pk is None:
        if instance.is_superuser and has_active_super_admin():
            deny("attempt to create a second Super Admin", instance)
        if instance.is_staff and not instance.is_superuser:
            deny("attempt to create a user with Django admin access", instance)
        return
    old = User._default_manager.filter(pk=instance.pk).values("is_superuser", "is_staff").first()
    if old is None:
        return
    if instance.is_superuser and not old["is_superuser"] and has_active_super_admin(exclude_pk=instance.pk):
        deny("attempt to promote an existing user to Super Admin", instance)
    if old["is_superuser"] and not instance.is_superuser:
        deny("attempt to remove Super Admin from the owner account", instance)
    if instance.is_staff and not old["is_staff"] and not instance.is_superuser:
        deny("attempt to give a non-Super-Admin Django admin access", instance)
    if old["is_superuser"] and not instance.is_staff:
        deny("attempt to remove Django admin access from the owner account", instance)


def _before_user_delete(sender, instance, **kwargs):
    if exclusive_enabled() and not allowed() and instance.is_superuser:
        deny("attempt to delete a Super Admin account", instance)


def _before_profile_save(sender, instance, raw=False, **kwargs):
    """A profile can only point at the Super Admin role if its user already IS the Super Admin (the role alone must never grant power)."""
    from . import permissions as catalog

    if raw or not exclusive_enabled() or allowed() or not instance.crm_role_id:
        return
    if instance.crm_role.key == catalog.SUPER_ADMIN and not instance.user.is_superuser:
        deny("attempt to point a profile at the Super Admin role", instance.user)


def _before_group_change(sender, instance, action, pk_set, reverse=False, **kwargs):
    """Adding someone to the Super Admin role's Django group is the same as granting the role."""
    from . import permissions as catalog
    from .models import Role

    if action != "pre_add" or not pk_set or not exclusive_enabled() or allowed():
        return
    group_ids = set(Role.all_orgs.filter(key=catalog.SUPER_ADMIN).values_list("group_id", flat=True)) if hasattr(Role, "all_orgs") else \
        set(Role.objects.filter(key=catalog.SUPER_ADMIN).values_list("group_id", flat=True))
    User = get_user_model()
    if not reverse:                              # user.groups.add(group, ...)
        if group_ids & set(pk_set) and not instance.is_superuser:
            deny("attempt to add a user to the Super Admin group", instance)
    elif instance.pk in group_ids:               # group.user_set.add(user, ...)
        if User._default_manager.filter(pk__in=pk_set, is_superuser=False).exists():
            deny("attempt to add users to the Super Admin group", None)


def connect():
    from .models import StaffProfile

    User = get_user_model()
    pre_save.connect(_before_profile_save, sender=StaffProfile, dispatch_uid="crm_super_admin_profile_guard", weak=False)
    m2m_changed.connect(_before_group_change, sender=User.groups.through, dispatch_uid="crm_super_admin_group_guard", weak=False)
    pre_save.connect(_before_user_save, sender=User, dispatch_uid="crm_super_admin_pre_save", weak=False)
    pre_delete.connect(_before_user_delete, sender=User, dispatch_uid="crm_super_admin_pre_delete", weak=False)
