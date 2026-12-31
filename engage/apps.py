from django.apps import AppConfig


class EngageConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "engage"
    verbose_name = "Growwex Engage AI"

    def ready(self):
        from .whatsapp import dashboard_providers  # noqa: F401  (registers the WhatsApp KPI/chart providers)
