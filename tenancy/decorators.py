from functools import wraps

from django.core.exceptions import PermissionDenied
from django.http import Http404

from .access import is_platform_owner
from .context import platform_scope


def platform_owner_required(view):
    """Server-side gate for every /platform/ view. Non-owners get 404 (the console's existence is not revealed).
    Runs the view in platform_scope (platform tooling, explicit and greppable)."""
    @wraps(view)
    def wrapped(request, *a, **kw):
        if not is_platform_owner(request.user):
            if request.user.is_authenticated:
                raise PermissionDenied("You do not have access to this page.")
            raise Http404()          # anonymous: the console is not acknowledged
        with platform_scope():
            return view(request, *a, **kw)
    return wrapped
