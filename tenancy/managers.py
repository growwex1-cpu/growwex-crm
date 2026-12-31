"""Fail-closed tenant manager.

TENANCY_MODE (settings):
  off      legacy behaviour: no filtering (used until step E of the migration plan, and by the legacy test-suites)
  shadow   no filtering, but every query made without a context / platform_scope is logged
  enforce  filter by the current organisation; with no context RAISE TenantContextMissing (never "return everything")
"""
import logging

from django.conf import settings
from django.db import models

from .context import TenantContextMissing, TenantViolation, get_current_org_id, is_platform_scope

log = logging.getLogger("tenancy")


def tenancy_mode():
    return getattr(settings, "TENANCY_MODE", "off")


class TenantQuerySet(models.QuerySet):
    """Scoping is resolved when the queryset is EVALUATED, not when it is built.

    Class-level querysets (ModelForm ``Meta`` FK fields, module constants) are created at import time with no organisation;
    they are re-scoped to the request's organisation the moment they run. A queryset that runs with neither a context nor
    ``platform_scope`` raises TenantContextMissing in enforce mode (never "everything").
    """

    _tenant_deferred = False

    def _clone(self):
        c = super()._clone()
        c._tenant_deferred = self._tenant_deferred
        return c

    def _resolve_tenant(self):
        if not self._tenant_deferred:
            return
        if is_platform_scope():
            self._tenant_deferred = False
            return
        org_id = get_current_org_id()
        if org_id is not None:
            self.query = self.filter(organization_id=org_id).query
            self._tenant_deferred = False
            return
        if tenancy_mode() == "enforce":
            raise TenantContextMissing(f"{self.model.__name__} queried without an organisation context")
        log.warning("tenancy shadow: %s queried without organisation context", self.model.__name__)
        self._tenant_deferred = False

    def _fetch_all(self):
        self._resolve_tenant()
        return super()._fetch_all()

    def iterator(self, *a, **kw):
        self._resolve_tenant()
        return super().iterator(*a, **kw)

    def count(self):
        self._resolve_tenant()
        return super().count()

    def exists(self):
        self._resolve_tenant()
        return super().exists()

    def aggregate(self, *a, **kw):
        self._resolve_tenant()
        return super().aggregate(*a, **kw)

    def in_bulk(self, *a, **kw):
        self._resolve_tenant()
        return super().in_bulk(*a, **kw)

    def update(self, **kwargs):
        if ("organization" in kwargs or "organization_id" in kwargs) and not is_platform_scope():
            raise TenantViolation("organization cannot be changed through QuerySet.update()")
        self._resolve_tenant()
        return super().update(**kwargs)

    def delete(self):
        self._resolve_tenant()
        return super().delete()

    def bulk_create(self, objs, *a, **kw):
        org_id = get_current_org_id()
        mode = tenancy_mode()
        for o in objs:
            if getattr(o, "organization_id", None) is None and org_id is not None and mode != "off":
                o.organization_id = org_id
            elif (mode == "enforce" and org_id is not None and not is_platform_scope()
                  and o.organization_id not in (None, org_id)):
                raise TenantViolation("bulk_create crosses an organisation boundary")
        if mode == "enforce" and org_id is None and not is_platform_scope():
            raise TenantContextMissing(f"{self.model.__name__} bulk_create without an organisation context")
        return super().bulk_create(objs, *a, **kw)


class TenantManager(models.Manager.from_queryset(TenantQuerySet)):
    """Default ``objects`` for every tenant model."""

    use_in_migrations = False

    def get_queryset(self):
        qs = super().get_queryset()
        mode = tenancy_mode()
        if mode == "off" or is_platform_scope():
            return qs
        org_id = get_current_org_id()
        if org_id is None:
            qs._tenant_deferred = True       # resolved (or refused) at evaluation time
            return qs
        return qs.filter(organization_id=org_id)


class UnscopedManager(models.Manager):
    """``all_orgs``: the ONLY unscoped path. Allow-listed modules only (see guard script)."""
