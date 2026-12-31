from django.db import models

from .context import TenantViolation, get_current_org_id, is_platform_scope
from .managers import TenantManager, UnscopedManager, tenancy_mode


class TenantModel(models.Model):
    """Abstract base for every tenant-owned table. Every row carries ``organization``.

    * ``objects``   scoped, fail-closed (see managers.py)
    * ``all_orgs``  explicit unscoped manager for platform code
    The column is NULLABLE until migration step F (plan section 3) so the previous release keeps working.
    """

    organization = models.ForeignKey(
        "tenancy.Organization", null=True, blank=True, on_delete=models.PROTECT, db_index=True, related_name="+", editable=False,
    )

    objects = TenantManager()
    all_orgs = UnscopedManager()

    class Meta:
        abstract = True
        base_manager_name = "all_orgs"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A NEW instance (keyword construction, not a DB row) takes the current organisation immediately, so model/form
        # validation (per-organisation unique constraints) sees it before save().
        if not args and self.organization_id is None and "organization" not in kwargs and "organization_id" not in kwargs:
            ctx = get_current_org_id()
            if ctx is not None:
                self.organization_id = ctx

    def save(self, *args, **kwargs):
        mode = tenancy_mode()
        if mode != "off":
            ctx = get_current_org_id()
            if self.organization_id is None and ctx is not None:
                self.organization_id = ctx
            elif (ctx is not None and self.organization_id is not None and self.organization_id != ctx
                  and not is_platform_scope()):
                raise TenantViolation(f"{type(self).__name__} save crosses organisation boundary")
            if self.organization_id is None and mode == "enforce" and not is_platform_scope():
                raise TenantViolation(f"{type(self).__name__} saved without an organisation")
        elif self.organization_id is None:
            ctx = get_current_org_id()
            if ctx is not None:
                self.organization_id = ctx
        if self.organization_id is not None and mode != "off":
            for f in self._meta.concrete_fields:
                if f.is_relation and f.many_to_one and f.name != "organization" and f.is_cached(self):
                    rel = f.get_cached_value(self)
                    rel_org = getattr(rel, "organization_id", None)
                    if rel is not None and isinstance(rel, TenantModel) and rel_org is not None and rel_org != self.organization_id:
                        raise TenantViolation(f"{type(self).__name__}.{f.name} points at another organisation's {type(rel).__name__}")
        super().save(*args, **kwargs)
