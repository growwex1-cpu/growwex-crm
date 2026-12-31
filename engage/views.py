"""Engage AI workspace shell views (Phase 01: shell, navigation and design-system reference only)."""
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from crm.decorators import permission_required

from . import dashboard, navigation as nav

# Same decorator as the rest of the CRM: anonymous -> login, deactivated account/role -> signed out,
# missing permission -> 403. The attendance gate is NOT bypassed: crm.middleware.AttendanceRequiredMiddleware
# runs before any view and treats every namespaced URL (including these) as gated.
engage_required = permission_required(nav.VIEW_PERM)


def _render(request, template, *, module, title=None, description="", extra=None):
    ctx = {
        "nav_sections": nav.build_nav(request.user, module.key),
        "active_module": module,
        "page_title": title or module.label,
        "page_description": description,
        "breadcrumbs": nav.breadcrumbs_for(module),
        "can_manage_engage": request.user.has_perm(f"crm.{nav.MANAGE_PERM}"),
        "crm_home_url": reverse("dashboard"),
        "overview_url": reverse("engage:overview"),
    }
    ctx.update(extra or {})
    return render(request, template, ctx)


@engage_required
@require_GET
def overview(request):
    """Engage dashboard. All data comes from engage.dashboard (real data only; unbuilt modules show Coming soon)."""
    data = dashboard.build_dashboard(request.user, request.GET)
    return _render(
        request, "engage/overview.html", module=nav.MODULES["overview"],
        title=data["greeting"],
        description=f"{data['today_label']}. Your customer engagement workspace; modules appear here as they are released.",
        extra=data)


@engage_required
@require_GET
def module_page(request, slug):
    if slug in nav.LEGACY_SLUGS:   # old Phase 01 URL: keep it working (access is re-checked by the target page)
        target = nav.LEGACY_SLUGS[slug]
        return redirect(reverse("engage:module", kwargs={"slug": target}) if target else reverse("engage:overview"))
    module = nav.BY_SLUG.get(slug)
    if module is None:
        raise Http404("Unknown Engage AI page")
    if not nav.can_see(request.user, module):
        raise PermissionDenied("This Engage AI area is only available to admins.")
    if module.status == nav.AVAILABLE:  # defensive: a shipped module must have its own URL and view
        raise Http404("This page has its own route")
    return _render(request, "engage/planned.html", module=module, title=module.label,
                   description=module.summary,
                   extra={"section": nav.SECTION_OF[module.key]})


@engage_required
@require_GET
def design_system(request):
    """Living reference of every shared component (sample values are for layout only, never real data)."""
    module = nav.Module("design-system", "Design system", "layers", "design-system", nav.AVAILABLE)
    crumbs = [{"label": "Engage AI", "url": reverse("engage:overview")},
              {"label": "Design system", "url": None}]
    return _render(request, "engage/design_system.html", module=module,
                   title="Design system",
                   description="Reference for the shared Engage AI components. Sample values are for layout only.",
                   extra={"breadcrumbs": crumbs})
