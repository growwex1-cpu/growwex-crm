"""Lift sign-in / MFA lockouts early (support tool). Lockouts expire by themselves; this is only for an urgent legitimate case.

    python manage.py auth_throttle_clear --username jane --ip 203.0.113.9 --all-expired
"""
from django.core.management.base import BaseCommand
from django.utils import timezone

from tenancy import throttle
from tenancy.audit import platform_audit
from tenancy.models import AuthThrottle


class Command(BaseCommand):
    help = "Clear sign-in throttle counters for a username and/or IP, or purge old rows."

    def add_arguments(self, parser):
        parser.add_argument("--username")
        parser.add_argument("--ip")
        parser.add_argument("--purge-older-than-days", type=int)

    def handle(self, *a, **o):
        n = 0
        if o["username"]:
            ident = o["username"].strip().lower()
            for scope in ("login:acct", "owner:acct"):
                n += AuthThrottle.objects.filter(scope=scope, key_hash=throttle._h(ident)).update(fail_count=0, lock_level=0, locked_until=None)
            if o["ip"]:
                n += AuthThrottle.objects.filter(scope="login:pair", key_hash=throttle._h(f"{ident}|{o['ip']}")).update(fail_count=0, lock_level=0, locked_until=None)
        if o["ip"]:
            for scope in ("login:ip", "owner:ip", "mfa:ip"):
                n += AuthThrottle.objects.filter(scope=scope, key_hash=throttle._h(o["ip"])).update(fail_count=0, lock_level=0, locked_until=None)
        if o["purge_older_than_days"]:
            n += throttle.purge_old(o["purge_older_than_days"])
        platform_audit(None, "auth_throttle_cleared", detail=f"rows={n} username_given={bool(o['username'])} ip_given={bool(o['ip'])}")
        self.stdout.write(f"{n} throttle row(s) cleared/purged.")
