"""The one registry behind the workspace switcher. What is listed here is what the account may open; every destination
view still enforces its own permission, so this is navigation and never the protection itself.

The CURRENT workspace comes from the URL being served, never from browser storage."""
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from .packages import has_product

KEYS = ("crm", "engage", "platform")


def _links(user, rows):
    """rows: (label, url name, any-of permissions or None). Only actions this account holds are listed."""
    return [{"label": label, "url": reverse(name)} for label, name, perms in rows
            if perms is None or any(user.has_perm(f"crm.{p}") for p in perms)]


def current_key(request):
    match = getattr(request, "resolver_match", None)
    if request.path_info.startswith("/engage/"):
        return "engage"
    if match and (match.namespace == "platform" or match.url_name == "ops_dashboard"):
        return "platform"
    return "crm"


def available(request):
    user = request.user
    org = getattr(request, "organization", None)
    owner = getattr(request, "is_platform_owner", False)
    no_org = "Open an organisation first (Platform Management, then Organisations)."
    lead_list = ("All Leads", "all_leads", None) if user.has_perm("crm.leads_view_all") else ("My Leads", "my_leads", None)
    out = [{"key": "crm", "name": "Growwex CRM", "icon": "layout-dashboard", "about": "Leads, contacts and follow-ups",
            "url": reverse("dashboard"), "reason": "" if org else no_org,
            "links": _links(user, [
                ("CRM Dashboard", "dashboard", None), lead_list,
                ("Contacts", "contacts", ("contacts_view", "contacts_view_all")),
                ("Follow-ups", "followups", ("followups_view",)),
                ("Calling", "calling_dashboard", ("calling_view", "calling_view_all", "calling_devices_manage", "calling_numbers_manage")),
                ("Reports", "reports", ("analytics_view",)), ("Analytics", "performance", ("analytics_view",)),
                ("Staff Management", "staff_list", ("staff_view",))])}]
    if user.has_perm("crm.engage_view"):
        reason = no_org if not org else "" if has_product(org.pk, "engage") else "Your organisation's package does not include Engage AI."
        out.append({"key": "engage", "name": "Growwex Engage AI", "icon": "sparkles", "about": "Customer engagement",
                    "url": reverse("engage:overview"), "reason": reason,
                    "links": _links(user, [("Engage Dashboard", "engage:overview", None),
                                           ("WhatsApp Cloud API", "engage:whatsapp_cloud_api", ("engage_manage",))])})
    if owner:
        names = [("Platform Overview", "overview"), ("Organisations", "organisations"), ("Users and Organisation Admins", "users"),
                 ("Subscriptions", "subscriptions"), ("Packages and Plans", "packages"), ("Finance", "finance"),
                 ("Payments", "payments"), ("Invoices", "invoices"), ("Platform Activity", "activity"), ("Global Settings", "settings")]
        links = [{"label": label, "url": reverse(f"platform:{n}")} for label, n in names]
        links.insert(-1, {"label": "Operations", "url": reverse("ops_dashboard")})
        out.append({"key": "platform", "name": "Platform Management", "icon": "layout-grid", "about": "All organisations",
                    "url": reverse("platform:overview"), "reason": "", "links": links})
    return out


def switcher(request):
    items, key = available(request), current_key(request)
    for item in items:
        item["active"] = item["key"] == key
        for link in item["links"]:
            link["active"] = link["url"] == request.path
    return {"items": items, "current": next((i for i in items if i["active"]), items[0])}


@login_required
@require_GET
def go(request, key):
    """Switch workspace: check permission, then open its dashboard. Session and organisation context are untouched."""
    if key not in KEYS:
        raise Http404()
    item = next((i for i in available(request) if i["key"] == key), None)
    if item is None:
        raise PermissionDenied("You do not have access to this workspace.")
    if item["reason"]:
        return render(request, "403.html", {"exception": item["reason"]}, status=403)
    return redirect(item["url"])
