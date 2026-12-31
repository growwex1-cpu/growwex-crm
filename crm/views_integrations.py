"""
Settings > Integrations > n8n Automation: add, edit, enable/disable, test and delete n8n workflow webhooks.

Security model
* Every action needs the "Change settings" permission (admin-level roles); other staff get 403. All actions are POST only
  and go through Django's CSRF middleware (no csrf_exempt anywhere here).
* The saved URL is never sent back to the browser: cards show a masked form, and the edit field is "paste a new URL to
  replace it" (blank keeps the current one). The URL never appears in page JavaScript, messages, audit entries or logs.
* URLs are validated (https in production, no credentials, no private/internal destinations).
"""
import logging

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from tenancy.owner_security import reauth_required
from . import services, webhook_urls, webhooks
from .decorators import permission_required
from .models import WebhookConfig
from .settings_store import set_setting

logger = logging.getLogger("crm.n8n")

MAX_WORKFLOWS = 50

SOURCE_LABELS = {
    "database": "Saved in CRM settings",
    "legacy": "Previous CRM setting",
    "shared": "Shared with Password Reset Email (same n8n workflow)",
    "environment": "Server environment variable",
    "none": "Not configured",
}


def _wants_json(request):
    return request.headers.get("x-requested-with") == "XMLHttpRequest" or "application/json" in request.headers.get("accept", "")


def _back():
    return redirect(f"{reverse('settings_page')}?section=integrations")


def _status(resolved, row):
    """(label, css) for the Connection Status badge."""
    if not resolved.enabled:
        return "Disabled", "warn"
    if not resolved.configured:
        return "Not configured", "warn"
    if row.last_status == WebhookConfig.STATUS_SUCCESS:
        return "Connected", "ok"
    if row.last_status == WebhookConfig.STATUS_FAILED:
        return "Failing", "bad"
    return "Not tested yet", "info"


def build_cards():
    """One dict per workflow for the settings template. Contains the MASKED URL only."""
    cards = []
    for row in WebhookConfig.objects.all():
        resolved = webhooks.resolve_row(row)
        label, css = _status(resolved, row)
        cards.append({
            "row": row, "key": row.key, "name": row.name, "description": row.description, "enabled": resolved.enabled,
            "is_system": row.is_system, "masked_url": webhook_urls.mask_url(resolved.url),
            "source": SOURCE_LABELS[resolved.source], "configured": resolved.configured,
            "status_label": label, "status_css": css,
        })
    return cards


def _clean_text(value, limit):
    return " ".join(str(value or "").split())[:limit]


def _mirror_lead_sync(row, user, url_changed):
    """Lead Sync keeps the previous release's two settings in step, so rolling the code back never loses configuration."""
    set_setting("n8n_enabled", row.is_enabled, user)
    if url_changed:
        set_setting("n8n_webhook_url", row.url, user)


def _audit(request, key, summary, details):
    try:
        services.log_audit(request.user, "settings_changed", summary, details, "settings", key)
    except Exception:  # noqa: BLE001 - an audit hiccup must not undo the admin's change
        logger.exception("could not audit webhook change for %s", key)


@permission_required("settings_manage")
@require_POST
@reauth_required
def webhook_save(request, key):
    row = get_object_or_404(WebhookConfig, key=key)
    name = _clean_text(request.POST.get("name"), 120)
    if not name:
        messages.error(request, "Workflow name is required.")
        return _back()
    new_url = (request.POST.get("url") or "").strip()
    clear = request.POST.get("clear_url") == "on"
    if new_url:
        error = webhook_urls.validate_url(new_url, allow_http=webhooks.allow_http())
        if error:
            messages.error(request, f"{row.name}: {error}")
            return _back()

    before = {"name": row.name, "enabled": row.is_enabled, "url": webhook_urls.mask_url(row.url)}
    row.name = name
    row.description = _clean_text(request.POST.get("description"), 300)
    row.is_enabled = request.POST.get("enabled") == "on"
    url_changed = False
    if new_url and new_url != row.url:
        row.url, url_changed = new_url, True
    elif clear and row.url:
        row.url, url_changed = "", True
    if url_changed:
        row.last_status, row.last_http_status = WebhookConfig.STATUS_UNKNOWN, None   # the old result no longer applies
    row.updated_by = request.user
    with transaction.atomic():
        row.save()
        if row.key == webhooks.LEAD_SYNC:
            _mirror_lead_sync(row, request.user, url_changed)
    after = {"name": row.name, "enabled": row.is_enabled, "url": webhook_urls.mask_url(row.url)}
    diff = {k: {"from": before[k], "to": after[k]} for k in after if before[k] != after[k]}
    if diff:
        _audit(request, row.key, f"n8n workflow \u201c{row.name}\u201d updated", {"changes": diff})
    messages.success(request, f"{row.name} saved." + (" Use Test Connection to check the new URL." if url_changed and row.url else ""))
    return _back()


@permission_required("settings_manage")
@require_POST
@reauth_required
def webhook_create(request):
    name = _clean_text(request.POST.get("name"), 120)
    key = (request.POST.get("key") or "").strip().lower() or webhook_urls.slugify_key(name)
    url = (request.POST.get("url") or "").strip()
    if not name:
        messages.error(request, "Workflow name is required.")
        return _back()
    error = webhook_urls.validate_key(key) or webhook_urls.validate_url(url, allow_http=webhooks.allow_http())
    if error:
        messages.error(request, error)
        return _back()
    if WebhookConfig.objects.count() >= MAX_WORKFLOWS:
        messages.error(request, f"You can configure at most {MAX_WORKFLOWS} workflows.")
        return _back()
    try:
        with transaction.atomic():
            row = WebhookConfig.objects.create(
                key=key, name=name, description=_clean_text(request.POST.get("description"), 300), url=url,
                is_enabled=request.POST.get("enabled") == "on", is_system=False,
                sort_order=200 + WebhookConfig.objects.count(), updated_by=request.user)
    except IntegrityError:
        messages.error(request, f"A workflow with the key \u201c{key}\u201d already exists. Choose a different key.")
        return _back()
    _audit(request, row.key, f"n8n workflow \u201c{row.name}\u201d added", {"key": row.key, "url": webhook_urls.mask_url(row.url)})
    messages.success(request, f"{row.name} added.")
    return _back()


@permission_required("settings_manage")
@require_POST
@reauth_required
def webhook_delete(request, key):
    row = get_object_or_404(WebhookConfig, key=key)
    if row.is_system:
        messages.error(request, f"{row.name} is used by built-in CRM features and cannot be deleted. You can disable it or clear its URL instead.")
        return _back()
    name, masked = row.name, webhook_urls.mask_url(row.url)
    row.delete()
    _audit(request, key, f"n8n workflow \u201c{name}\u201d deleted", {"key": key, "url": masked})
    messages.success(request, f"{name} deleted.")
    return _back()


@permission_required("settings_manage")
@require_POST
def webhook_test(request, key):
    row = get_object_or_404(WebhookConfig, key=key)
    result = webhooks.test_connection(row.key)
    _audit(request, row.key, f"n8n workflow \u201c{row.name}\u201d connection test: {'ok' if result.ok else 'failed'}",
           {"ok": result.ok, "http_status": result.http_status})
    if _wants_json(request):
        row.refresh_from_db()
        label, css = _status(webhooks.resolve_row(row), row)
        return JsonResponse({
            "ok": result.ok, "message": result.message, "http_status": result.http_status, "elapsed_ms": result.elapsed_ms,
            "status_label": label, "status_css": css,
            "checked_at": timezone.localtime(row.last_checked_at).strftime("%d %b %Y, %H:%M") if row.last_checked_at else "",
        })
    (messages.success if result.ok else messages.error)(request, f"{row.name}: {result.message}")
    return _back()
