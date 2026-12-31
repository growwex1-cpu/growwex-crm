"""Django admin restricted to authorised Platform Owners (decision approved by the owner).

* has_permission() requires an ACTIVE PlatformOwner row (verified server-side on EVERY admin URL: all admin views are wrapped
  by AdminSite.admin_view, which calls has_permission()). is_superuser / is_staff alone are NOT sufficient.
* The login form refuses non-owners too, so a staff/superuser flag cannot be used to get a session into /admin/.
* Admin views run in platform_scope (they are platform tooling) and every state-changing admin request is audited.
"""
from django.contrib.admin import AdminSite
from django.contrib.admin.forms import AdminAuthenticationForm
from django.core.exceptions import ValidationError

from .access import is_platform_owner
from .audit import platform_audit
from .context import platform_scope


class PlatformOwnerAuthenticationForm(AdminAuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not is_platform_owner(user):
            raise ValidationError("Only the platform owner may sign in to the Django admin.", code="invalid_login")


class PlatformAdminSite(AdminSite):
    login_form = PlatformOwnerAuthenticationForm

    def has_permission(self, request):
        user = request.user
        return bool(user.is_active and user.is_staff and is_platform_owner(user))

    def admin_view(self, view, cacheable=False):
        inner = super().admin_view(view, cacheable)

        def wrapped(request, *args, **kwargs):
            if request.method not in ("GET", "HEAD", "OPTIONS") and self.has_permission(request):
                platform_audit(request, "django_admin_write", detail=f"{request.method} {request.path}")
            with platform_scope():
                return inner(request, *args, **kwargs)
        wrapped.__name__ = getattr(view, "__name__", "admin_view")
        return wrapped
