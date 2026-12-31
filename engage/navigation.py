"""
Engage AI navigation registry: the single source of truth for the sidebar, the mobile navigation, the breadcrumbs
and the placeholder pages.

Honesty rule: every module that is not built yet is registered with status PLANNED. It is shown in the sidebar with
a "Soon" tag and its page says plainly that nothing works there yet. Nothing here fakes functionality. When a later
phase ships a module, change its status to AVAILABLE and point ``view`` at the real URL name.

Visibility in the navigation is cosmetic only. Every view re-checks the permission on the server
(engage.views), so hiding a link is never the protection.
"""
from dataclasses import dataclass, field
from typing import Optional, Tuple

from django.urls import reverse

AVAILABLE = "available"
PLANNED = "planned"

VIEW_PERM = "engage_view"      # open the workspace (any role an admin has granted it to)
MANAGE_PERM = "engage_manage"  # settings, integrations, credentials: admin-level by default


@dataclass(frozen=True)
class Module:
    key: str
    label: str
    icon: str                      # name in static/img/icons.svg
    slug: Optional[str]            # URL slug under /engage/ (None = the overview page)
    status: str = PLANNED
    perm: str = VIEW_PERM
    summary: str = ""
    route: Optional[str] = None      # URL name of the module's own page (available modules); None = placeholder page


@dataclass(frozen=True)
class Section:
    key: str
    label: str
    icon: str
    modules: Tuple[Module, ...] = field(default_factory=tuple)


SECTIONS = (
    Section("overview", "Overview", "layout-dashboard", (
        Module("overview", "Overview", "layout-dashboard", None, AVAILABLE,
               summary="Workspace dashboard."),
    )),
    Section("whatsapp", "WhatsApp", "message-square", (
        Module("whatsapp-cloud-api", "WhatsApp Cloud API", "link", "whatsapp-cloud-api", AVAILABLE, MANAGE_PERM,
               summary="Connect a WhatsApp Business number through the Meta Cloud API. Admin only.",
               route="engage:whatsapp_cloud_api"),
        Module("whatsapp-templates", "WhatsApp Template Manager", "file-text", "whatsapp-templates",
               summary="Create and manage approved WhatsApp message templates."),
        Module("whatsapp-campaigns", "WhatsApp Campaigns", "target", "whatsapp-campaigns",
               summary="Plan, schedule and track WhatsApp broadcast campaigns."),
        Module("crm-followup-reminders", "CRM Follow-up Reminders", "clock", "crm-followup-reminders",
               summary="Send CRM follow-up reminders to customers on WhatsApp."),
        Module("whatsapp-inbox", "WhatsApp Unified Inbox", "inbox", "whatsapp-inbox",
               summary="A shared inbox for WhatsApp conversations."),
    )),
    Section("email", "Email", "mail", (
        Module("email-campaigns", "Email Marketing", "mail", "email-campaigns",
               summary="Design, send and measure email marketing campaigns."),
        Module("email-inbox", "Email Inbox", "inbox", "email-inbox",
               summary="A shared inbox for customer email."),
    )),
    Section("ai", "AI Studio", "sparkles", (
        Module("chatbots", "Rule-Based Chatbot", "message-square", "chatbots",
               summary="Build and publish rule-based conversational chatbots."),
        Module("agentic-ai", "Agentic AI", "sparkles", "agentic-ai",
               summary="Goal-driven AI agents that can take actions."),
        Module("adaptive-ai", "Adaptive AI", "activity", "adaptive-ai",
               summary="Models that adapt to engagement over time."),
        Module("knowledge-base", "Knowledge Base", "clipboard-list", "knowledge-base",
               summary="Source content that grounds chatbots and agents."),
    )),
    Section("automation", "Automation", "zap", (
        Module("workflow-builder", "Workflow Builder", "shuffle", "workflow-builder",
               summary="Visual builder for multi-step automations."),
        Module("ai-workflow-generator", "AI Workflow Generator", "sparkles", "ai-workflow-generator",
               summary="Describe a goal and get a draft workflow."),
        Module("templates-library", "Templates Library", "layers", "templates-library",
               summary="Ready-made templates to start from."),
    )),
    Section("management", "Management", "sliders-horizontal", (
        Module("analytics", "Analytics", "chart-line", "analytics",
               summary="Channel and campaign performance."),
        Module("integrations", "Integrations", "link", "integrations", PLANNED, MANAGE_PERM,
               summary="Provider connections and API credentials. Admin only."),
        Module("settings", "Settings", "settings", "settings", PLANNED, MANAGE_PERM,
               summary="Workspace configuration. Admin only."),
    )),
)

# Phase 01 URLs that no longer have their own page. They redirect (302, so a later module can reuse the slug) to the
# module that absorbed them; nothing that existed returns 404. Value = slug of the target, or "" for the overview.
LEGACY_SLUGS = {
    "email-templates": "email-campaigns",        # templates belong to Email Marketing
    "workflow-templates": "templates-library",
    "execution-history": "workflow-builder",
    "contacts-audiences": "",                    # contacts stay in the CRM; not an Engage module in the intended list
}


MODULES = {m.key: m for s in SECTIONS for m in s.modules}
BY_SLUG = {m.slug: m for m in MODULES.values() if m.slug}
SECTION_OF = {m.key: s for s in SECTIONS for m in s.modules}


def module_url(module):
    if module.route:
        return reverse(module.route)
    if module.slug is None:
        return reverse("engage:overview")
    return reverse("engage:module", kwargs={"slug": module.slug})


def can_see(user, module):
    return bool(user.has_perm(f"crm.{module.perm}"))


def build_nav(user, active_key=None):
    """Sidebar structure filtered to what this account may open (cosmetic; views enforce it again)."""
    out = []
    for section in SECTIONS:
        items = []
        for m in section.modules:
            if not can_see(user, m):
                continue
            items.append({
                "key": m.key, "label": m.label, "icon": m.icon, "url": module_url(m),
                "planned": m.status == PLANNED, "active": m.key == active_key,
                "admin_only": m.perm == MANAGE_PERM,
            })
        if items:
            out.append({"key": section.key, "label": section.label, "icon": section.icon,
                        "items": items, "active": any(i["active"] for i in items),
                        "url": items[0]["url"], "single": len(items) == 1 and section.key == "overview"})
    return out


def breadcrumbs_for(module):
    crumbs = [{"label": "Engage AI", "url": reverse("engage:overview")}]
    if module.key == "overview":
        return [{"label": "Engage AI", "url": None}]
    section = SECTION_OF.get(module.key)   # standalone pages (e.g. the design-system reference) have no section
    if section is not None:
        crumbs.append({"label": section.label, "url": None})
    crumbs.append({"label": module.label, "url": None})
    return crumbs
