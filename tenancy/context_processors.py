def tenancy_nav(request):
    """Flags for the sidebar: who may see the Platform / Organisation links. Display only: the views enforce access themselves.
    Uses what the middleware already loaded, so it costs no extra query."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    owner = getattr(request, "is_platform_owner", False)
    org = getattr(request, "organization", None)
    m = getattr(request, "membership", None)
    admin = bool(m is not None and m.org_role == "admin" and org is not None and m.organization_id == org.pk)
    from .access import WORKSPACE_SESSION_KEY

    in_workspace = bool(owner and org is not None and request.session.get(WORKSPACE_SESSION_KEY) == org.pk)
    from django.utils.functional import SimpleLazyObject
    from .workspaces import switcher           # lazy: only pages that draw the switcher pay for it
    return {"workspaces": SimpleLazyObject(lambda: switcher(request)), "tn_workspace": org if in_workspace else None, "tn_is_owner": owner, "tn_org": org, "tn_is_org_admin": admin or (owner and org is not None)}
