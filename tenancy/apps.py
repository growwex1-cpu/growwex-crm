from django.apps import AppConfig


class TenancyConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "tenancy"
    verbose_name = "Platform tenancy"

    def ready(self):
        from . import signals  # noqa: F401
        from django.core.checks import Warning, register

        @register()
        def platform_owner_exists(app_configs, **kwargs):
            from django.db import connection
            try:
                if "tenancy_platformowner" not in connection.introspection.table_names():
                    return []
                from .models import PlatformOwner
                if not PlatformOwner.objects.filter(is_active=True).exists():
                    return [Warning("No active Platform Owner exists: /admin/ and the platform console are unreachable.",
                                    hint="Run: python manage.py promote_platform_owner <username>", id="tenancy.W001")]
            except Exception:  # database not ready (first migrate)
                return []
            return []
