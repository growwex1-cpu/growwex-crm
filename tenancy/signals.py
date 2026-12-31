import logging

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db.models.signals import post_save, pre_delete, pre_save
from django.dispatch import receiver

from .context import get_current_org_id
from .models import Organization, OrganizationMembership, PlatformOwner
from . import prefixes

log = logging.getLogger("tenancy")


class LastPlatformOwnerProtected(PermissionDenied):
    pass


@receiver(pre_delete, sender=PlatformOwner, dispatch_uid="tenancy_last_owner_delete")
def _protect_last_owner_delete(sender, instance, **kw):
    if instance.is_active and not PlatformOwner.objects.filter(is_active=True).exclude(pk=instance.pk).exists():
        raise LastPlatformOwnerProtected("At least one active Platform Owner must always exist.")


@receiver(pre_save, sender=PlatformOwner, dispatch_uid="tenancy_last_owner_deactivate")
def _protect_last_owner_deactivate(sender, instance, raw=False, **kw):
    if raw or instance.pk is None or instance.is_active:
        return
    if not PlatformOwner.objects.filter(is_active=True).exclude(pk=instance.pk).exists():
        raise LastPlatformOwnerProtected("At least one active Platform Owner must always exist.")


@receiver(post_save, sender=settings.AUTH_USER_MODEL, dispatch_uid="tenancy_auto_membership")
def _membership_for_new_user(sender, instance, created, raw=False, **kw):
    """A user created while an organisation context is active (an org admin adding staff) joins THAT organisation.
    Never from request data: the context comes from the creator's own membership."""
    if raw or not created:
        return
    org_id = get_current_org_id()
    if org_id is None:
        return
    OrganizationMembership.objects.get_or_create(
        user_id=instance.pk, organization_id=org_id,
        defaults={"org_role": "admin" if (instance.is_superuser or instance.is_staff) else "member", "is_active": True})


@receiver(post_save, sender=Organization, dispatch_uid="tenancy_prefix_cache")
def _drop_prefix_cache(sender, instance, **kw):
    prefixes.invalidate(instance.pk)


# ---- sign-in throttling and owner session audit -------------------------------------------------------------------------
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed  # noqa: E402

from . import throttle as _throttle  # noqa: E402

user_login_failed.connect(_throttle.on_login_failed, dispatch_uid="gwx_throttle_login_failed")


@receiver(user_logged_in, dispatch_uid="gwx_owner_login_audit")
def _owner_signed_in(sender, request, user, **kwargs):
    from .access import is_platform_owner
    from .audit import platform_audit
    if request is not None and is_platform_owner(user):
        import time
        request.session["gwx.owner.started"] = request.session["gwx.owner.last_seen"] = time.time()   # a new session clock per sign-in
        platform_audit(request, "owner_login", detail="password accepted; authenticator check pending")


@receiver(user_logged_out, dispatch_uid="gwx_owner_logout_audit")
def _owner_signed_out(sender, request, user, **kwargs):
    from .access import is_platform_owner
    from .audit import platform_audit
    if request is not None and user is not None and is_platform_owner(user):
        platform_audit(user, "owner_logout", detail="signed out")


@receiver(user_logged_in, dispatch_uid="gwx_login_history")
def _login_history(sender, request, user, **kwargs):
    from .access import is_platform_owner
    from .audit import platform_audit
    if request is None:
        return
    from .factors import start_session
    start_session(request, user)
    if not is_platform_owner(user):          # owners are recorded above as owner_login
        platform_audit(request, "login_success", detail=request.headers.get("user-agent", "")[:200])


@receiver(user_login_failed, dispatch_uid="gwx_login_failed_history")
def _login_failed_history(sender, credentials, request=None, **kwargs):
    from django.contrib.auth import get_user_model
    from .audit import platform_audit
    user = get_user_model().objects.filter(username__iexact=str(credentials.get("username", ""))).first()
    if user is not None and request is not None:                     # unknown names are not stored (may be a mistyped password)
        event = platform_audit(request, "login_failed", detail="incorrect password")
        if event is not None:
            type(event).objects.filter(pk=event.pk).update(actor=user)


@receiver(post_save, sender=settings.AUTH_USER_MODEL, dispatch_uid="gwx_password_changed")
def _password_changed(sender, instance, created, raw=False, **kwargs):
    if not created and not raw and getattr(instance, "_password", None) is not None:
        from .audit import platform_audit
        platform_audit(instance, "password_changed", detail="password was changed")
