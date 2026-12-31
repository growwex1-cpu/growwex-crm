"""Sets the organisation context for each request from SERVER-SIDE facts only.

Order of authority:
  1. A PlatformOwner may have an audited workspace selection in their session (set only by tenancy.views_platform.switch).
     The session value is ignored for everybody else, so a normal user cannot switch by editing a cookie/URL/body.
  2. Otherwise the signed-in user's single ACTIVE OrganizationMembership.
Nothing is read from GET/POST/headers.
"""
import logging

from django.contrib import messages
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from .access import WORKSPACE_SESSION_KEY, identity
from .context import TenantContextMissing, reset_current_org, set_current_org
from .models import Organization, STATUS_ARCHIVED
from .managers import tenancy_mode
from .packages import has_product

log = logging.getLogger("tenancy")
OPEN_PATH_PREFIXES = ("/static/", "/api/", "/webhook/", "/platform/", "/admin/")  # token/own-auth surfaces + platform console
OPEN_URL_NAMES = {"login", "request_demo", "logout", "register", "password_reset", "password_reset_done", "password_reset_confirm",
                  "password_reset_complete", "email_verify"}


def _wants_json(request):
    return request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in request.headers.get("accept", "")


def _deny(request, message):
    if _wants_json(request):
        return JsonResponse({"error": "organisation_unavailable", "detail": message}, status=403)
    resp = render(request, "403.html", {"exception": message}, status=403)
    return resp


class TenantContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.organization = None
        request.membership = None
        request.org_membership = None
        request.is_platform_owner = False
        token = None
        user = getattr(request, "user", None)
        path = request.path_info
        if user is not None and user.is_authenticated:
            m, owner = identity(user)
            request.membership = m
            request.is_platform_owner = owner
            request.org_membership = m
            org = None
            ws_id = request.session.get(WORKSPACE_SESSION_KEY) if owner else None
            if ws_id:
                org = Organization.objects.filter(pk=ws_id).exclude(status=STATUS_ARCHIVED).first()
                if org is None:
                    request.session.pop(WORKSPACE_SESSION_KEY, None)
            if org is None:
                if m is not None:
                    org = m.organization
                    if not org.is_usable and not owner:
                        if path.startswith("/logout") or path == reverse("logout"):
                            pass
                        else:
                            return _deny(request, f"Your organisation is {org.get_status_display().lower()}. Please contact the platform owner.")
                elif not owner and tenancy_mode() == "enforce" and not path.startswith(("/static/", "/api/", "/webhook/")):
                    if not (path == reverse("logout") or path == reverse("login")):
                        return _deny(request, "Your account is not linked to an organisation.")
            if org is not None:
                request.organization = org
                if path.startswith("/engage/") and not has_product(org.pk, "engage"):
                    return _deny(request, "Your organisation's package does not include Engage AI. Ask the platform owner to add it.")
                token = set_current_org(org)
        try:
            return self.get_response(request)
        finally:
            if token is not None:
                reset_current_org(token)

    def process_exception(self, request, exception):
        """A signed-in account with no organisation reached an organisation page. (A try/except around get_response never
        sees this: Django has already turned the view's exception into a 500 by then.)"""
        user = getattr(request, "user", None)
        if not isinstance(exception, TenantContextMissing) or user is None or not user.is_authenticated:
            return None
        if request.organization is not None:
            return None                     # an organisation WAS set: that is a real bug and must stay visible as one
        log.warning("tenant context missing on %s (user=%s)", request.path_info, user.pk)
        if request.is_platform_owner and request.method == "GET" and not _wants_json(request):
            messages.info(request, "Open an organisation first to use its CRM pages.")
            return redirect("platform:overview")
        return _deny(request, "No organisation workspace is selected.")

