from django.apps import AppConfig


class CrmConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "crm"

    def ready(self):
        from django.db.models.signals import post_migrate

        from . import rbac, settings_store, signals, super_admin_guard  # noqa: F401  (registers the post_save signals + per-request settings snapshot)

        super_admin_guard.connect()   # exclusive Super Admin: database-level guard on User saves/deletes

        # After migrate / flush: make sure the shipped roles exist (never alters existing roles or staff).
        post_migrate.connect(rbac.post_migrate_seed, sender=self, dispatch_uid="crm_seed_default_roles")
