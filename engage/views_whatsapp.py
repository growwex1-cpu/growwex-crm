"""WhatsApp Cloud API settings + webhook (Phase 03). Every sensitive endpoint is a POST, CSRF-protected and gated
server-side by engage_manage. The webhook is the single unauthenticated endpoint: it is protected by Meta's HMAC
signature over the raw body and is CSRF-exempt for that reason only."""
import json
import logging

from django.contrib import messages
from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from crm.decorators import permission_required
from tenancy.context import organization_context, platform_scope

from . import navigation as nav
from .models import WhatsAppApiError, WhatsAppConfig, WhatsAppMessage
from .views import _render
from .whatsapp import crypto, forwarder, gateway, service, signature, validators

log = logging.getLogger("engage.whatsapp")
manage_required = permission_required(nav.MANAGE_PERM)
MAX_WEBHOOK_BYTES = 1_000_000


def _mask_number(n):
    return ("\u2022\u2022\u2022\u2022" + n[-4:]) if n else ""


def _page_context(request, cfg, one_time_token=""):
    status = "not_connected"
    if service.has_credentials(cfg):
        status = {"connected": "connected", "error": "error"}.get(cfg.connection_status, "unverified")
    secrets_view = []
    for name, label in (("access_token", "Access token"), ("app_secret", "App secret"), ("verify_token", "Webhook verify token")):
        src = service.secret_source(cfg, name)
        hint = getattr(cfg, f"{name}_last4", "") if cfg else ""
        secrets_view.append({"name": name, "label": label, "source": src, "mask": crypto.mask(hint) if src == "stored" else ""})
    recent = []
    for m in WhatsAppMessage.objects.select_related("created_by")[:10]:
        recent.append({"direction": m.direction, "number": _mask_number(m.wa_id), "type": m.message_type, "status": m.status,
                       "template": m.template_name, "when": timezone.localtime(m.created_at).strftime("%d %b, %H:%M"),
                       "error": m.error_message})
    return {
        "cfg": cfg, "wa_status": status, "secrets_view": secrets_view, "encryption_ready": crypto.is_configured(),
        "webhook_url": service.webhook_url(request), "recent_messages": recent,
        "api_errors": list(WhatsAppApiError.objects.all()[:10]),
        "fwd": gateway.stats(),
        "one_time_token": one_time_token,
        "last_checked": timezone.localtime(cfg.last_checked_at).strftime("%d %b %Y, %H:%M") if cfg and cfg.last_checked_at else "",
        "last_success": timezone.localtime(cfg.last_success_at).strftime("%d %b %Y, %H:%M") if cfg and cfg.last_success_at else "",
        "webhook_verified": timezone.localtime(cfg.webhook_verified_at).strftime("%d %b %Y, %H:%M") if cfg and cfg.webhook_verified_at else "",
        "last_webhook": timezone.localtime(cfg.last_webhook_at).strftime("%d %b %Y, %H:%M") if cfg and cfg.last_webhook_at else "",
        "recipients": [_mask_number(n) for n in validators.parse_recipient_list(cfg.test_recipients)] if cfg and cfg.test_recipients else [],
        "recipients_text": cfg.test_recipients if cfg else "",
    }


def _render_page(request, cfg, one_time_token=""):
    module = nav.MODULES["whatsapp-cloud-api"]
    return _render(request, "engage/whatsapp_cloud_api.html", module=module, title="WhatsApp Cloud API",
                   description="Connect Growwex Engage to the official Meta WhatsApp Business Cloud API.",
                   extra=_page_context(request, cfg, one_time_token))


@manage_required
@require_GET
def settings_page(request):
    return _render_page(request, service.get_config())


@manage_required
@require_POST
def save_settings(request):
    cfg, errors, changed = service.save_credentials(request.user, request.POST)
    if errors:
        for e in errors:
            messages.error(request, e)
    else:
        messages.success(request, "Settings saved." + (" Secrets are encrypted and cannot be shown again." if changed else "")
                         + " Run Test Connection to verify them.")
    return redirect("engage:whatsapp_cloud_api")


@manage_required
@require_POST
def test_connection(request):
    cfg = service.get_config()
    if cfg is None or not service.has_credentials(cfg):
        messages.error(request, "Save the WABA ID, Phone Number ID and access token first.")
        return redirect("engage:whatsapp_cloud_api")
    result = service.check_connection(cfg)
    (messages.success if result["ok"] else messages.error)(
        request, result["message"] + (" " + result["hint"] if result["hint"] else ""))
    return redirect("engage:whatsapp_cloud_api")


@manage_required
@require_POST
def new_verify_token(request):
    """Generate a verify token, store it encrypted and show it ONCE in this response (it is needed to paste into Meta)."""
    if not crypto.is_configured():
        messages.error(request, "ENGAGE_ENCRYPTION_KEY is not set on the server, so the token cannot be stored safely.")
        return redirect("engage:whatsapp_cloud_api")
    cfg = service.get_config(create=True)
    token = service.generate_verify_token()
    cfg.verify_token_enc, cfg.verify_token_last4, cfg.webhook_verified_at, cfg.updated_by = crypto.encrypt(token), crypto.last4(token), None, request.user
    cfg.save()
    service.crm_services.log_audit(request.user, "engage_whatsapp_config", "WhatsApp webhook verify token regenerated", {})
    response = _render_page(request, cfg, one_time_token=token)
    response["Cache-Control"] = "no-store"
    return response


@manage_required
@require_POST
def forward_retry(request):
    n = gateway.retry_failed()
    messages.success(request, f"{n} forwarding delivery(ies) queued for another attempt." if n else "Nothing to retry.")
    return redirect("engage:whatsapp_cloud_api")


@manage_required
@require_POST
def forward_dispatch(request):
    if gateway.forwarding_problem(request) != "":
        messages.error(request, "n8n forwarding (URL and gateway token) is not configured or is rejected, so nothing was sent. Waiting events are kept.")
    else:
        gateway.kick()
        messages.success(request, "Delivery of waiting events started.")
    return redirect("engage:whatsapp_cloud_api")


@manage_required
@require_POST
def forward_discard(request):
    if request.POST.get("confirm") != "DISCARD":
        messages.error(request, "Type DISCARD to confirm. Discarded events will never be forwarded to n8n.")
    else:
        n = gateway.discard_pending()
        service.crm_services.log_audit(request.user, "engage_whatsapp_forwarding", "Queued n8n forwards discarded", {"count": n})
        messages.success(request, f"{n} waiting forward(s) discarded.")
    return redirect("engage:whatsapp_cloud_api")


@manage_required
@require_POST
def send_template(request):
    try:
        msg = service.send_test_template(request.user, request.POST.get("to"), request.POST.get("template_name"),
                                         request.POST.get("language"), request.POST.getlist("param"))
        messages.success(request, "Test template accepted by WhatsApp. Delivery status will update via the webhook.")
    except service.SendRefused as e:
        messages.error(request, str(e))
    return redirect("engage:whatsapp_cloud_api")


@manage_required
@require_POST
def send_text(request):
    try:
        service.send_test_text(request.user, request.POST.get("to"), request.POST.get("body"))
        messages.success(request, "Test text accepted by WhatsApp.")
    except service.SendRefused as e:
        messages.error(request, str(e))
    return redirect("engage:whatsapp_cloud_api")


# ------------------------------------------------------------------ webhook
def _payload_phone_ids(payload):
    ids = set()
    for entry in (payload.get("entry") or []) if isinstance(payload, dict) else []:
        for change in (entry.get("changes") or []) if isinstance(entry, dict) else []:
            value = change.get("value") if isinstance(change, dict) else None
            meta = value.get("metadata") if isinstance(value, dict) else None
            pid = meta.get("phone_number_id") if isinstance(meta, dict) else None
            if pid:
                ids.add(str(pid))
    return ids


def _org_for_webhook_post(raw):
    """Organisation that owns this event, from the phone_number_id inside it. Returns (org_id, reason).
    Unknown / ambiguous / multi-organisation payloads resolve to None. (Only while exactly ONE WhatsApp config exists on the
    whole platform does the legacy single-company fallback apply (it ends when a second organisation configures WhatsApp).)"""
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "malformed"
    ids = _payload_phone_ids(payload)
    waba_ids = {str(e.get("id")) for e in (payload.get("entry") or []) if isinstance(e, dict) and e.get("id")} if isinstance(payload, dict) else set()
    with platform_scope():
        if not ids and waba_ids:                          # e.g. template-status events carry only the WhatsApp Business Account id
            orgs = set(WhatsAppConfig.all_orgs.filter(waba_id__in=waba_ids).values_list("organization_id", flat=True))
            if len(orgs) == 1:
                return orgs.pop(), "ok"
        rows = list(WhatsAppConfig.all_orgs.filter(phone_number_id__in=ids).values_list("organization_id", flat=True)) if ids else []
        if rows:
            orgs = set(rows)
            return (orgs.pop(), "ok") if len(orgs) == 1 and len(rows) == len(ids) else (None, "ambiguous")
        only = list(WhatsAppConfig.all_orgs.values_list("organization_id", "phone_number_id")[:2])
    # LEGACY single-company compatibility (documented in docs/tenancy/PHASE2_KNOWN_ISSUES.md). It applies ONLY when ALL hold:
    #   * ENGAGE_LEGACY_SINGLE_ORG_ROUTING is on (default on; set 0 to disable),
    #   * exactly ONE WhatsApp configuration exists on the whole platform (a second organisation configuring WhatsApp ends it),
    #   * the event names NO phone number that differs from the configured one (an event for another number is never ours),
    #   * and, as always, the signature still has to verify with that organisation's own app secret.
    if (getattr(settings, "ENGAGE_LEGACY_SINGLE_ORG_ROUTING", True) and len(only) == 1 and only[0][0] is not None):
        cfg_phone = only[0][1]
        if ids and cfg_phone:
            return None, "phone_number_id_not_configured_here"
        return only[0][0], "legacy_single_config"
    return None, "unknown_phone_number_id"


def _org_for_webhook_verify(params):
    """GET verification: the verify token identifies the configuration (constant-time compare against each stored token)."""
    import hmac
    token = params.get("hub.verify_token", "")
    if not token:
        return None
    with platform_scope():
        for cfg in WhatsAppConfig.all_orgs.exclude(organization__isnull=True):
            try:
                stored = service.get_secret(cfg, "verify_token")
            except crypto.SecretDecryptError:
                continue
            if stored and hmac.compare_digest(stored.encode(), token.encode()):
                return cfg.organization_id
    return None


@csrf_exempt
def whatsapp_webhook(request):
    """Entry point: decide the organisation from the event itself, then process INSIDE that organisation."""
    if request.method == "GET":
        org_id = _org_for_webhook_verify(request.GET)
        if org_id is None:
            return HttpResponse("Verification failed", status=403, content_type="text/plain")
    elif request.method == "POST":
        try:
            if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_WEBHOOK_BYTES:
                return HttpResponse(status=413)
        except ValueError:
            return HttpResponse(status=400)
        org_id, reason = _org_for_webhook_post(request.body)
        if reason == "malformed":
            return HttpResponse("Malformed payload", status=400, content_type="text/plain")
        if org_id is None:
            from tenancy.audit import platform_audit
            platform_audit(None, "webhook_unrouted", detail=f"WhatsApp event discarded: {reason}")
            log.warning("whatsapp webhook discarded: %s", reason)
            return JsonResponse({"status": "ignored"})
    else:
        return HttpResponse(status=405)
    with organization_context(org_id):
        return _whatsapp_webhook_in_org(request)


def _whatsapp_webhook_in_org(request):
    cfg = service.get_config()
    if request.method == "GET":
        try:
            token = service.get_secret(cfg, "verify_token") if cfg else ""
        except crypto.SecretDecryptError:
            token = ""
        challenge = signature.verify_challenge(request.GET, token)
        if challenge is None:
            return HttpResponse("Verification failed", status=403, content_type="text/plain")
        # Never let Meta's "Verify and save" (the production cutover) succeed while events could be dropped or rejected:
        # first-time verification needs the App Secret saved and n8n forwarding configured (or explicitly off). Re-verification
        # of an already active webhook is allowed; events are queued durably meanwhile.
        ready = gateway.cutover_readiness(request)
        if not forwarder.verification_allowed(ready["blockers"], ready["previously_verified"]):
            log.warning("whatsapp webhook verification refused: %s", "; ".join(ready["blockers"]))
            return HttpResponse("Verification refused by Growwex: " + " ".join(ready["blockers"]) +
                                " Nothing was changed. Fix this in Growwex (Engage > WhatsApp Cloud API) and verify again.",
                                status=403, content_type="text/plain")
        if ready["ready"]:
            type(cfg).objects.filter(pk=cfg.pk).update(webhook_verified_at=timezone.now())
        else:
            log.warning("whatsapp webhook re-verified while not ready (%s); events stay queued", "; ".join(ready["blockers"]))
        return HttpResponse(challenge, content_type="text/plain")
    if request.method != "POST":
        return HttpResponse(status=405)
    try:
        if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_WEBHOOK_BYTES:
            return HttpResponse(status=413)
    except ValueError:
        return HttpResponse(status=400)
    try:
        app_secret = service.get_secret(cfg, "app_secret") if cfg else ""
    except crypto.SecretDecryptError:
        app_secret = ""
    raw = request.body
    if not signature.verify_signature(app_secret, raw, request.META.get("HTTP_X_HUB_SIGNATURE_256")):
        log.warning("whatsapp webhook rejected: invalid or missing signature")      # never log the body
        return HttpResponse("Invalid signature", status=403, content_type="text/plain")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return HttpResponse("Malformed payload", status=400, content_type="text/plain")
    try:
        # Durable-first: the raw event (and its forwarding outbox row) is committed before anything else happens, so a
        # Growwex processing problem can never lose or delay an event for n8n, and vice versa. See gateway.py.
        result = gateway.ingest(raw, request.META, request)
    except Exception:
        log.exception("whatsapp webhook could not durably store the event")      # 500 makes Meta retry
        return HttpResponse(status=500)
    return JsonResponse(result)
