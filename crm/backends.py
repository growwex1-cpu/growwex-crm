"""
Plugs the CRM's roles into Django's standard permission API, so the rest of the code (and templates) simply use
``user.has_perm("crm.leads_export")`` / ``{% if perms.crm.leads_export %}``.

Django superusers (Super Admin) are granted everything by Django itself before any backend is asked. For everybody
else the permissions come from crm.rbac.effective_codenames: the role's Django group, or every permission for the
original admin flag; an inactive account or an inactive role holds nothing. Result is cached on the user object, i.e.
for ONE request only, so a revoked permission applies on the very next request.
"""
from . import permissions as catalog, rbac


class RolePermissionBackend:
    def authenticate(self, request, **credentials):
        return None  # authentication stays with ModelBackend; this backend only answers permission questions

    def get_user(self, user_id):
        return None

    def get_all_permissions(self, user_obj, obj=None):
        if obj is not None or not getattr(user_obj, "is_authenticated", False) or not user_obj.is_active:
            return set()
        cached = getattr(user_obj, "_crm_perm_cache", None)
        if cached is None:
            cached = user_obj._crm_perm_cache = {catalog.full(c) for c in rbac.effective_codenames(user_obj)}
        return cached

    def has_perm(self, user_obj, perm, obj=None):
        return perm in self.get_all_permissions(user_obj, obj)

    def has_module_perms(self, user_obj, app_label):
        return False  # the Django admin site keeps using ModelBackend / is_superuser
