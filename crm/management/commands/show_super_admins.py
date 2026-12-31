"""
python manage.py show_super_admins : read-only list of accounts that currently hold Super Admin (Django superuser) access.
Exactly one is expected. Nothing is changed; if several exist (an older install) they are listed, never downgraded automatically.
"""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

from crm import super_admin_guard as guard
from tenancy.commands import platform_command


@platform_command
class Command(BaseCommand):
    help = "List Super Admin accounts (read-only)."

    def handle(self, *args, **options):
        users = list(get_user_model()._default_manager.filter(is_superuser=True).order_by("date_joined"))
        self.stdout.write(f"Exclusive Super Admin policy: {'ON' if guard.exclusive_enabled() else 'OFF'}")
        for u in users:
            self.stdout.write(f"  #{u.pk} {u.username}  active={u.is_active}  last_login={u.last_login:%Y-%m-%d %H:%M}" if u.last_login
                              else f"  #{u.pk} {u.username}  active={u.is_active}  last_login=never")
        active = [u for u in users if u.is_active]
        if len(active) == 1:
            self.stdout.write(self.style.SUCCESS("Exactly one active Super Admin."))
        elif not active:
            self.stdout.write(self.style.WARNING("No active Super Admin: use `promote_super_admin <user> --confirm` (recovery) or `createsuperuser`."))
        else:
            self.stdout.write(self.style.WARNING(f"{len(active)} active Super Admins. The policy blocks creating more, but never downgrades existing ones; "
                                                 "review whether each should keep full access."))
