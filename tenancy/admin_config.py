from django.contrib.admin.apps import AdminConfig


class PlatformAdminConfig(AdminConfig):
    """Swaps Django's default admin site for the Platform-Owner-only one (imported lazily: forms need the app registry)."""
    default_site = "tenancy.admin_site.PlatformAdminSite"
