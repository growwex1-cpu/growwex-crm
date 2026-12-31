import os

from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model
from tenancy.commands import platform_command


@platform_command
class Command(BaseCommand):
    help = "Create the initial Django superuser if it does not already exist."

    def handle(self, *args, **options):
        User = get_user_model()

        username = os.environ.get("DJANGO_SUPERUSER_USERNAME")
        email = os.environ.get("DJANGO_SUPERUSER_EMAIL")
        password = os.environ.get("DJANGO_SUPERUSER_PASSWORD")

        if not username or not password:
            self.stdout.write(
                self.style.WARNING(
                    "Superuser environment variables are not configured. Skipping."
                )
            )
            return

        from crm import super_admin_guard as guard

        if guard.exclusive_enabled() and guard.has_active_super_admin() and not User.objects.filter(username=username).exists():
            self.stdout.write(self.style.WARNING(
                "A Super Admin already exists and the exclusive Super Admin policy allows exactly one. "
                "DJANGO_SUPERUSER_USERNAME names a different account: nothing was created."))
            return

        if User.objects.filter(username=username).exists():
            self.stdout.write(
                self.style.SUCCESS(
                    f"Superuser '{username}' already exists. Nothing to do."
                )
            )
            return

        with guard.allow_super_admin_change():
            user = User.objects.create_superuser(
                username=username,
                email=email or "",
                password=password,
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"Superuser '{user.username}' created successfully."
            )
        )