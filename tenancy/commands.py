"""Organisation context for management commands (cron / Render jobs).

* ``@per_organization``: the command body runs once PER active organisation, each inside that organisation's context
  (``--org <slug>`` limits it to one). Nothing else is needed in the command; its ORM calls are scoped automatically.
* ``@platform_command``: platform-level maintenance (queue claiming, diagnostics, recovery). Runs in ``platform_scope``.
  Allow-listed in docs/tenancy/PLATFORM_LEVEL_ALLOWLIST.md.
"""
from django.core.management.base import CommandError

from .context import organization_context, platform_scope


def per_organization(cls):
    orig_add, orig_handle = cls.add_arguments, cls.handle

    def add_arguments(self, parser):
        orig_add(self, parser)
        parser.add_argument("--org", dest="org_slug", default=None, help="Run for one organisation only (slug); default: every active one.")

    def handle(self, *args, **options):
        from .models import Organization

        slug = options.pop("org_slug", None)
        with platform_scope():
            qs = Organization.objects.filter(status="active")
            if slug:
                qs = qs.filter(slug=slug)
            orgs = list(qs.order_by("pk"))
        if slug and not orgs:
            raise CommandError(f"No active organisation '{slug}'.")
        result = None
        for org in orgs:
            self.stderr.write(f"[organisation {org.slug}]")
            with organization_context(org):
                result = orig_handle(self, *args, **options)
        return result

    cls.add_arguments, cls.handle = add_arguments, handle
    return cls


def platform_command(cls):
    orig_handle = cls.handle

    def handle(self, *args, **options):
        with platform_scope():
            return orig_handle(self, *args, **options)

    cls.handle = handle
    return cls
