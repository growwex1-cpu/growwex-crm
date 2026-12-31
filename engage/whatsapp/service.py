"""
WhatsApp Cloud API service layer (Django side): configuration, secrets, connection check, guarded test sending,
webhook event processing, 24-hour window. Nothing here sends to a customer automatically, and nothing is bulk:
the only send entry points are send_test_template / send_test_text, restricted to an administrator-authorised
recipient list. Future phases add their own guarded entry points on top of GraphClient.
"""
import logging
import secrets as pysecrets
from datetime import timedelta
import os

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from crm import services as crm_services
from crm.models import Contact, normalize_phone

from ..models import WhatsAppApiError, WhatsAppConfig, WhatsAppMessage, WhatsAppWebhookEvent
from . import crypto, validators
from .client import GraphClient, GraphError, message_id_from, sanitize

log = logging.getLogger("engage.whatsapp")

WORKSPACE = "default"
ENV_VARS = {"access_token": "WHATSAPP_ACCESS_TOKEN", "app_secret": "WHATSAPP_APP_SECRET", "verify_token": "WHATSAPP_VERIFY_TOKEN"}
SERVICE_WINDOW = timedelta(hours=24)
MAX_TEST_SENDS_PER_HOUR = 20
KEEP_API_ERRORS = 50
DEFAULT_GRAPH_VERSION = os.environ.get("WHATSAPP_GRAPH_VERSION", "v23.0")
RANK = {"queued": 0, "sent": 1, "delivered": 2, "read": 3}


class SendRefused(Exception):
    """A guard rail or Meta rejected the send. Message is safe to show to the administrator."""


# ------------------------------------------------------------------ config
def get_config(create=False):
    cfg = WhatsAppConfig.objects.filter(workspace_key=WORKSPACE).first()
    if cfg is None and create:
        cfg = WhatsAppConfig.objects.create(workspace_key=WORKSPACE, graph_version=DEFAULT_GRAPH_VERSION)
    return cfg


def secret_source(cfg, name):
    """'env' (environment variable wins), 'stored' (encrypted in the database) or 'missing'."""
    if os.environ.get(ENV_VARS[name], "").strip():
        return "env"
    return "stored" if cfg is not None and getattr(cfg, f"{name}_enc") else "missing"


def _env_applies(cfg):
    """Environment-variable secrets are the legacy single-company credentials: they belong to Growwex ONLY. Any other
    organisation must store its own credentials, so one organisation can never sign / send with another's secrets."""
    if cfg is None or cfg.organization_id is None:
        return True
    from tenancy.models import Organization
    return Organization.objects.filter(pk=cfg.organization_id, slug="growwex").exists()


def get_secret(cfg, name):
    """Plain secret for server-side use only. '' when missing. Raises crypto.SecretDecryptError if unreadable."""
    env = os.environ.get(ENV_VARS[name], "").strip()
    if env and _env_applies(cfg):
        return env
    enc = getattr(cfg, f"{name}_enc", "") if cfg is not None else ""
    return crypto.decrypt(enc) if enc else ""


def has_credentials(cfg):
    return bool(cfg and cfg.waba_id and cfg.phone_number_id and secret_source(cfg, "access_token") != "missing")


def webhook_url(request):
    base = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
    path = reverse("engage:whatsapp_webhook")
    if base:
        return base + path
    url = request.build_absolute_uri(path)
    if url.startswith("http://") and not request.get_host().startswith(("localhost", "127.0.0.1")):
        url = "https://" + url[len("http://"):]      # Meta only calls https; the proxy may hide the scheme from Django
    return url


def generate_verify_token():
    return pysecrets.token_urlsafe(24)


def save_credentials(user, data):
    """Validate and store. Blank secret fields keep the stored value. Returns (cfg, errors, changed_field_names)."""
    cfg = get_config(create=True)
    errors, changed = [], []

    def run(label, fn, *a):
        try:
            return fn(*a)
        except ValueError as e:
            errors.append(str(e))
            return None

    waba = run("WABA ID", validators.clean_id, data.get("waba_id"), "WhatsApp Business Account ID")
    phone = run("Phone Number ID", validators.clean_id, data.get("phone_number_id"), "Phone Number ID")
    app_id = (data.get("app_id") or "").strip()
    app_id = run("App ID", validators.clean_id, app_id, "Meta App ID") if app_id else ""
    version = run("Version", validators.clean_graph_version, data.get("graph_version") or DEFAULT_GRAPH_VERSION)
    recipients = run("Recipients", validators.parse_recipient_list, data.get("test_recipients"))
    new_secrets = {}
    for name, label in (("access_token", "Access token"), ("app_secret", "App secret"), ("verify_token", "Verify token")):
        raw = (data.get(name) or "").strip()
        if raw:
            val = run(label, validators.clean_secret, raw, label, 16 if name != "verify_token" else 12)
            if val:
                new_secrets[name] = val
    if new_secrets and not crypto.is_configured():
        errors.append("ENGAGE_ENCRYPTION_KEY is not set on the server, so secrets cannot be stored safely. See the setup guide.")
    if errors:
        return cfg, errors, []

    identity_before = (cfg.waba_id, cfg.phone_number_id, cfg.app_id, cfg.graph_version)
    cfg.waba_id, cfg.phone_number_id, cfg.app_id, cfg.graph_version = waba, phone, app_id, version
    cfg.test_recipients = "\n".join(recipients)
    for name, val in new_secrets.items():
        setattr(cfg, f"{name}_enc", crypto.encrypt(val))
        setattr(cfg, f"{name}_last4", crypto.last4(val))
        changed.append(name)
    identity_changed = identity_before != (waba, phone, app_id, version) or "access_token" in new_secrets
    if identity_changed:    # never keep showing "Connected" for settings that have not been verified
        cfg.connection_status = WhatsAppConfig.STATUS_UNKNOWN
        cfg.display_phone_number = cfg.verified_name = cfg.quality_rating = cfg.waba_name = ""
        cfg.last_error = ""
    if "verify_token" in new_secrets:
        cfg.webhook_verified_at = None
    cfg.updated_by = user
    with transaction.atomic():
        cfg.save()
        crm_services.log_audit(user, "engage_whatsapp_config", "WhatsApp Cloud API settings updated",
                               {"secrets_replaced": changed, "identity_changed": identity_changed})
    return cfg, [], changed


# ------------------------------------------------------------- API errors
def record_api_error(operation, exc):
    WhatsAppApiError.objects.create(operation=operation[:30], http_status=getattr(exc, "status", None),
                                    code=str(getattr(exc, "code", "") or "")[:20], message=sanitize(str(exc)),
                                    fbtrace_id=getattr(exc, "fbtrace_id", "") or "")
    keep = list(WhatsAppApiError.objects.values_list("id", flat=True)[:KEEP_API_ERRORS])
    WhatsAppApiError.objects.exclude(id__in=keep).delete()


def _client(cfg):
    token = get_secret(cfg, "access_token")
    if not token:
        raise SendRefused("The access token is not set.")
    return GraphClient(token, cfg.graph_version)


# -------------------------------------------------------- connection check
def check_connection(cfg):
    """Real authenticated calls to Meta. Connected only if they succeed. Returns {'ok','message','hint'}."""
    now = timezone.now()
    cfg.last_checked_at = now
    problems = [n for n, v in (("WABA ID", cfg.waba_id), ("Phone Number ID", cfg.phone_number_id)) if not v]
    try:
        if problems:
            raise SendRefused("Missing: " + ", ".join(problems) + ".")
        client = _client(cfg)
        phone = client.get_phone_number(cfg.phone_number_id)
        waba = client.get_waba(cfg.waba_id)
    except (SendRefused, crypto.SecretDecryptError) as e:
        msg = str(e) if isinstance(e, SendRefused) else "Stored credentials cannot be decrypted. Check ENGAGE_ENCRYPTION_KEY or re-enter the token."
        return _fail(cfg, msg, "")
    except GraphError as e:
        record_api_error("check_connection", e)
        return _fail(cfg, str(e), e.hint)
    cfg.connection_status = WhatsAppConfig.STATUS_CONNECTED
    cfg.last_success_at, cfg.last_error = now, ""
    cfg.display_phone_number = str(phone.get("display_phone_number") or "")[:40]
    cfg.verified_name = str(phone.get("verified_name") or "")[:120]
    cfg.quality_rating = str(phone.get("quality_rating") or "")[:20]
    cfg.waba_name = str(waba.get("name") or "")[:120]
    cfg.save()
    return {"ok": True, "message": "Connected to the WhatsApp Cloud API.", "hint": ""}


def _fail(cfg, message, hint):
    cfg.connection_status = WhatsAppConfig.STATUS_ERROR
    cfg.last_error = sanitize(message + (" " + hint if hint else ""))[:500]
    cfg.save()
    return {"ok": False, "message": sanitize(message), "hint": hint}


# ------------------------------------------------------------ 24h window
def window_open(wa_id, now=None):
    cut = (now or timezone.now()) - SERVICE_WINDOW
    return WhatsAppMessage.objects.filter(direction=WhatsAppMessage.DIR_IN, wa_id=wa_id).filter(
        Q(provider_at__gte=cut) | Q(provider_at__isnull=True, created_at__gte=cut)).exists()


# ------------------------------------------------------------- test sends
def _guard(cfg, to_raw):
    if not has_credentials(cfg) or cfg.connection_status != WhatsAppConfig.STATUS_CONNECTED:
        raise SendRefused("Run a successful connection test before sending.")
    try:
        to = validators.normalize_recipient(to_raw)
    except ValueError as e:
        raise SendRefused(str(e)) from None
    if to not in validators.parse_recipient_list(cfg.test_recipients):
        raise SendRefused("That number is not an authorised test recipient. Add it under Authorised test recipients first.")
    recent = WhatsAppMessage.objects.filter(direction=WhatsAppMessage.DIR_OUT, is_test=True,
                                            created_at__gte=timezone.now() - timedelta(hours=1)).count()
    if recent >= MAX_TEST_SENDS_PER_HOUR:
        raise SendRefused("Test send limit reached for this hour.")
    return to


def _dispatch(cfg, user, to, *, mtype, body="", template="", language="", send):
    msg = WhatsAppMessage.objects.create(direction=WhatsAppMessage.DIR_OUT, wa_id=to, message_type=mtype, body=body,
                                         template_name=template, template_language=language, status=WhatsAppMessage.QUEUED,
                                         is_test=True, created_by=user, contact_id=_match_contact(to))
    try:
        wamid = message_id_from(send())
        if not wamid:
            raise GraphError("Meta accepted the request but returned no message id.", kind="invalid_response", outcome_unknown=True)
    except GraphError as e:
        record_api_error("send_" + mtype, e)
        msg.status, msg.failed_at, msg.error_code = WhatsAppMessage.FAILED, timezone.now(), str(e.code or "")[:20]
        msg.error_message = sanitize(str(e))[:300]
        msg.save(update_fields=["status", "failed_at", "error_code", "error_message"])
        extra = " Delivery status is unknown; check before retrying." if e.outcome_unknown else (" " + e.hint if e.hint else "")
        raise SendRefused(sanitize(str(e)) + extra) from None
    with transaction.atomic():
        msg.wamid, msg.status, msg.sent_at = wamid, WhatsAppMessage.SENT, timezone.now()
        msg.save(update_fields=["wamid", "status", "sent_at"])
        _reconcile(msg)
    return msg


def send_test_template(user, to_raw, name, language, params):
    """One approved template to one authorised test recipient. Refuses unless Meta lists the template as APPROVED."""
    cfg = get_config()
    to = _guard(cfg, to_raw)
    try:
        name, language = validators.validate_template(name, language)
        components = validators.build_template_components(params)
    except ValueError as e:
        raise SendRefused(str(e)) from None
    client = _client(cfg)
    try:
        found = client.get_template(cfg.waba_id, name).get("data") or []
    except GraphError as e:
        record_api_error("template_lookup", e)
        raise SendRefused("Could not confirm the template is approved (" + sanitize(str(e)) + "). Nothing was sent.") from None
    statuses = {(t.get("language"), t.get("status")) for t in found if isinstance(t, dict) and t.get("name") == name}
    if (language, "APPROVED") not in statuses:
        seen = ", ".join(sorted(f"{l}: {s}" for l, s in statuses)) or "not found"
        raise SendRefused(f"Template \u201c{name}\u201d is not APPROVED in language {language} on this account ({seen}). Nothing was sent.")
    return _dispatch(cfg, user, to, mtype="template", template=name, language=language,
                     send=lambda: client.send_template(cfg.phone_number_id, to, name, language, components))


def send_test_text(user, to_raw, body):
    """Free-form text, only while the customer-service window is open for that number."""
    cfg = get_config()
    to = _guard(cfg, to_raw)
    try:
        body = validators.clean_text_body(body)
    except ValueError as e:
        raise SendRefused(str(e)) from None
    if not window_open(to):
        raise SendRefused("The 24-hour customer service window is closed for this number (no message received from it in the "
                          "last 24 hours). Meta only allows an approved template now. Nothing was sent.")
    client = _client(cfg)
    return _dispatch(cfg, user, to, mtype="text", body=body,
                     send=lambda: client.send_text(cfg.phone_number_id, to, body))


# --------------------------------------------------------------- webhooks
def _match_contact(wa_id):
    key = normalize_phone(wa_id)
    if len(key) < 7:
        return None
    ids = list(Contact.objects.filter(phone_normalized=key, is_deleted=False).values_list("pk", flat=True)[:2])
    return ids[0] if len(ids) == 1 else None       # ambiguous numbers are never linked


def apply_status(msg, status, ts, error_code="", error_message=""):
    ts = ts or timezone.now()
    if status == "failed":
        if msg.status in (WhatsAppMessage.DELIVERED, WhatsAppMessage.READ):
            return False
        msg.status, msg.failed_at = WhatsAppMessage.FAILED, ts
        msg.error_code, msg.error_message = error_code[:20], sanitize(error_message)[:300]
        msg.save(update_fields=["status", "failed_at", "error_code", "error_message"])
        return True
    field = {"sent": "sent_at", "delivered": "delivered_at", "read": "read_at"}[status]
    if getattr(msg, field) is None:
        setattr(msg, field, ts)
    if msg.status == WhatsAppMessage.FAILED or RANK[status] > RANK.get(msg.status, -1):
        msg.status = status
    msg.save(update_fields=["status", field])
    return True


def _reconcile(msg):
    """Apply status events that arrived before we knew this message's id (they were parked with applied=False)."""
    for ev in WhatsAppWebhookEvent.objects.filter(kind="status", wamid=msg.wamid, applied=False).order_by("event_at", "id"):
        apply_status(msg, ev.status_value, ev.event_at, ev.error_code, ev.error_message)
        ev.applied = True
        ev.save(update_fields=["applied"])


def process_events(events):
    """Idempotent. Call inside transaction.atomic(): a failure rolls the ledger rows back so Meta's retry reprocesses."""
    counts = {"messages": 0, "statuses": 0, "duplicates": 0, "unmatched": 0}
    for ev in events:
        if ev["kind"] == "message":
            obj, created = WhatsAppWebhookEvent.objects.get_or_create(
                dedupe_key=f"msg:{ev['wamid']}", defaults={"kind": "message", "wamid": ev["wamid"], "event_at": ev["timestamp"], "applied": True})
            if not created:
                counts["duplicates"] += 1
                continue
            WhatsAppMessage.objects.get_or_create(wamid=ev["wamid"], defaults={
                "direction": WhatsAppMessage.DIR_IN, "wa_id": ev["from"], "message_type": ev["type"], "body": ev["text"],
                "status": WhatsAppMessage.RECEIVED, "provider_at": ev["timestamp"], "contact_id": _match_contact(ev["from"])})
            counts["messages"] += 1
        else:
            obj, created = WhatsAppWebhookEvent.objects.get_or_create(
                dedupe_key=f"status:{ev['wamid']}:{ev['status']}",
                defaults={"kind": "status", "wamid": ev["wamid"], "status_value": ev["status"], "event_at": ev["timestamp"],
                          "error_code": ev["error_code"], "error_message": ev["error_message"], "applied": False})
            if not created:
                counts["duplicates"] += 1
                continue
            msg = WhatsAppMessage.objects.select_for_update().filter(wamid=ev["wamid"], direction=WhatsAppMessage.DIR_OUT).first()
            if msg is None:      # sent by another system on this number (e.g. n8n) or not recorded yet: keep parked, never invent
                counts["unmatched"] += 1
                continue
            apply_status(msg, ev["status"], ev["timestamp"], ev["error_code"], ev["error_message"])
            obj.applied = True
            obj.save(update_fields=["applied"])
            counts["statuses"] += 1
    return counts
