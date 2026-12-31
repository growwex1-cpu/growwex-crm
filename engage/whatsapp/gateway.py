"""
Webhook gateway (Django side). Growwex is the single endpoint Meta calls; it verifies the signature, durably stores the raw
request, forwards the ORIGINAL bytes + signature to n8n through a retrying outbox, and processes the event for itself.
The two consumers are independent by construction:
  * the raw event and its forward-delivery row are committed first, in their own transaction;
  * a Growwex processing failure never prevents or delays forwarding (the event is re-processed later from the stored bytes);
  * an n8n outage never prevents Growwex processing (the delivery is retried with back-off for days).
See docs/WHATSAPP_WEBHOOK_FANOUT.md.
"""
import hashlib
import json
import logging
import os
import threading
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Count, F, Max
from django.urls import reverse
from django.utils import timezone

from crm.models import Setting

from ..models import WhatsAppConfig, WhatsAppForwardDelivery, WhatsAppRawEvent, WhatsAppWebhookEvent
from . import crypto, forwarder, parser, service
from .client import sanitize

log = logging.getLogger("engage.whatsapp")

ENV_MODE = "WHATSAPP_FORWARDING"          # set to 'off' ONLY if Growwex should be the sole receiver (never queue for n8n)
ENV_TOKEN = "WHATSAPP_N8N_GATEWAY_TOKEN"     # shared secret sent to n8n in X-Growwex-Gateway-Token; environment only, never shown or logged
HEARTBEAT_KEY = "engage.wa.dispatcher_last_run"
STALE_AFTER = timedelta(minutes=10)
ENV_URL = "WHATSAPP_N8N_FORWARD_URL"      # secret-ish (n8n webhook paths are unguessable): environment only, never shown
TARGET = "n8n"
LEASE = timedelta(minutes=2)
LOCAL_MAX_ATTEMPTS = 5
BATCH = 20
ASYNC = os.environ.get("WHATSAPP_FORWARD_ASYNC", "1") != "0"      # tests run the dispatcher synchronously


def ledger_days():
    try:
        return max(7, int(os.environ.get("WHATSAPP_EVENT_LEDGER_DAYS", "30")))
    except ValueError:
        return 30


def retention_days():
    try:
        return max(1, int(os.environ.get("WHATSAPP_RAW_EVENT_RETENTION_DAYS", "7")))
    except ValueError:
        return 7


def forward_url():
    return os.environ.get(ENV_URL, "").strip()


def mode():
    return forwarder.forwarding_mode(os.environ.get(ENV_MODE, ""))


def own_hosts(request=None):
    hosts = {h for h in getattr(settings, "ALLOWED_HOSTS", []) if h and h != "*" and not h.startswith(".")}
    base = os.environ.get("PUBLIC_BASE_URL", "").strip()
    if base:
        hosts.add(urlsplit(base).hostname or "")
    if request is not None:
        hosts.add(request.get_host().split(":")[0])
    return hosts


def gateway_token():
    return os.environ.get(ENV_TOKEN, "").strip()


def forwarding_problem(request=None):
    """URL problem first, then gateway-token problem. '' only when BOTH are valid, i.e. a request may be sent to n8n."""
    return target_problem(request) or forwarder.token_problem(gateway_token())


def record_heartbeat(now=None):
    Setting.objects.update_or_create(key=HEARTBEAT_KEY, defaults={"value": (now or timezone.now()).isoformat()})


def last_heartbeat():
    row = Setting.objects.filter(key=HEARTBEAT_KEY).first()
    if not row:
        return None
    try:
        return datetime.fromisoformat(row.value)
    except ValueError:
        return None


def target_problem(request=None):
    """'' when forwarding is configured and valid, else the reason (or 'not configured')."""
    url = forward_url()
    if not url:
        return forwarder.NOT_CONFIGURED
    return forwarder.validate_target_url(url, own_hosts(request), reverse("engage:whatsapp_webhook"),
                                         allow_http=getattr(settings, "DEBUG", False))


# ------------------------------------------------------------------ ingress
def ingest(raw, meta, request=None, now=None):
    """Called by the webhook view AFTER the signature has been verified and the body is known to be JSON.
    Raises only if the durable store itself fails (the view then answers 500 so Meta retries).

    Rev 3 safety rule: the raw event and its n8n outbox row are created in ONE transaction, and whether the outbox row
    exists depends only on (a) forwarding not being explicitly switched off and (b) the request not being a looped forward.
    It never depends on the forward URL. A missing or invalid URL therefore cannot lose an event: the row simply waits
    (status pending, no attempt consumed) until the URL is valid and the dispatcher runs. A duplicate delivery from Meta
    re-checks (idempotently, via the unique (event, target) constraint) that the row exists."""
    now = now or timezone.now()
    looped = bool(meta.get("HTTP_X_GROWWEX_FORWARDED"))
    queue = forwarder.should_queue(mode(), looped)
    skip = mode() == "off" and not looped       # explicit opt-out: record that it was deliberately not queued, so that turning
    sha = hashlib.sha256(raw).hexdigest()       # forwarding on later never resurrects (and re-sends) events received while off
    with transaction.atomic():
        ev, created = WhatsAppRawEvent.objects.get_or_create(body_sha256=sha, defaults={
            "body": raw, "signature_256": (meta.get("HTTP_X_HUB_SIGNATURE_256") or "")[:100],
            "signature_sha1": (meta.get("HTTP_X_HUB_SIGNATURE") or "")[:100],
            "content_type": (meta.get("CONTENT_TYPE") or "")[:100], "user_agent": (meta.get("HTTP_USER_AGENT") or "")[:200],
            "arrived_forwarded": looped})
        if queue:
            WhatsAppForwardDelivery.objects.get_or_create(event=ev, target=TARGET, defaults={"next_attempt_at": now})
            if ev.arrived_forwarded:      # the authentic copy straight from Meta arrived after a looped copy: it must be forwarded
                WhatsAppRawEvent.objects.filter(pk=ev.pk).update(arrived_forwarded=False)
        elif skip:
            WhatsAppForwardDelivery.objects.get_or_create(event=ev, target=TARGET, defaults={
                "next_attempt_at": now, "status": "skipped", "last_error": "forwarding is switched off"})
    if mode() == "on" and forwarding_problem(request) == "":
        kick()            # also drains anything older that is due
    if not created:       # Meta re-delivered a request we already stored: acknowledge, never double-process or double-queue
        return {"status": "duplicate", "queued": queue, "forwarded": queue, "loop_guard": looped}
    process_local(ev, now)
    return {"status": "ok", "queued": queue, "forwarded": queue, "loop_guard": looped}


def process_local(ev, now=None):
    """Growwex's own processing from the stored bytes. Idempotent (event ledger), failures are recorded and retried later."""
    now = now or timezone.now()
    try:
        cfg = service.get_config()
        payload = json.loads(bytes(ev.body).decode("utf-8"))
        events = parser.parse_payload(payload, (cfg.phone_number_id or None) if cfg else None)
        with transaction.atomic():
            service.process_events(events)
            if cfg:
                WhatsAppConfig.objects.filter(pk=cfg.pk).update(last_webhook_at=now)
    except Exception as e:      # contained: forwarding and the HTTP acknowledgement do not depend on this
        log.exception("whatsapp local event processing failed (event %s)", ev.pk)
        WhatsAppRawEvent.objects.filter(pk=ev.pk).update(local_status="failed", local_attempts=F("local_attempts") + 1,
                                                         local_error=type(e).__name__[:300])
        return False
    WhatsAppRawEvent.objects.filter(pk=ev.pk).update(local_status="done", local_done_at=now, local_error="")
    return True


# ---------------------------------------------------------------- dispatcher
def kick():
    if ASYNC:
        from tenancy.context import start_thread

        start_thread(_background)
    else:
        dispatch_due()


def _background():
    try:
        dispatch_due()
    except Exception:
        log.exception("whatsapp forward dispatcher failed")
    finally:
        connection.close()


def dispatch_due(limit=BATCH, now=None):
    """Send due outbox rows, retry failed local processing, prune. Safe to call from many places at once: each row is
    claimed with an atomic UPDATE and a 2-minute lease, so a row is never sent by two workers at the same time."""
    now = now or timezone.now()
    summary = {"delivered": 0, "retry": 0, "unconfirmed": 0, "failed": 0, "local_retried": 0, "backfilled": 0}
    if mode() == "on":
        summary["backfilled"] = backfill_missing_deliveries(limit, now)
    url, token = forward_url(), gateway_token()
    # Without a valid URL AND gateway token nothing is touched: pending rows stay pending (no attempt consumed, never marked
    # delivered) and are picked up by the first dispatcher run after both are valid.
    if url and forwarding_problem() == "":
        ids = list(WhatsAppForwardDelivery.objects.filter(status="pending", next_attempt_at__lte=now)
                   .order_by("next_attempt_at").values_list("pk", flat=True)[:limit])
        for pk in ids:
            claimed = WhatsAppForwardDelivery.objects.filter(pk=pk, status="pending", next_attempt_at__lte=now).update(
                next_attempt_at=now + LEASE, attempts=F("attempts") + 1, last_attempt_at=now)
            if claimed != 1:
                continue
            d = WhatsAppForwardDelivery.objects.select_related("event").get(pk=pk)
            ev = d.event
            headers = forwarder.forward_headers({"signature_256": ev.signature_256, "signature_sha1": ev.signature_sha1,
                                                 "content_type": ev.content_type, "user_agent": ev.user_agent}, ev.body_sha256[:32], token)
            res = forwarder.deliver(url, bytes(ev.body), headers)
            upd = {"last_http_status": res.http_status, "last_error": sanitize(res.error, (url, token))[:300]}
            if res.outcome == forwarder.DELIVERED:
                upd.update(status="delivered", delivered_at=timezone.now(), last_error="")
            elif res.outcome == forwarder.UNCONFIRMED:
                upd.update(status="unconfirmed")
            else:
                delay = forwarder.retry_delay(d.attempts)
                if delay is None:
                    upd.update(status="failed")
                else:
                    upd.update(next_attempt_at=now + timedelta(seconds=delay))
            WhatsAppForwardDelivery.objects.filter(pk=pk).update(**upd)
            summary[upd.get("status", "retry")] = summary.get(upd.get("status", "retry"), 0) + 1
    for ev in WhatsAppRawEvent.objects.filter(local_status="failed", local_attempts__lt=LOCAL_MAX_ATTEMPTS)[:limit]:
        if process_local(ev, now):
            summary["local_retried"] += 1
    prune(now)
    try:
        record_heartbeat(now)
    except Exception:
        log.exception("could not record the dispatcher heartbeat")
    return summary


def backfill_missing_deliveries(limit=BATCH, now=None):
    """Repair: authentic (non-looped) stored events that have no outbox row (e.g. stored by an earlier build while the URL was
    missing) get one. Idempotent thanks to the unique (event, target) constraint."""
    now = now or timezone.now()
    made = 0
    for ev in WhatsAppRawEvent.objects.filter(arrived_forwarded=False, deliveries__isnull=True)[:limit]:
        _, created = WhatsAppForwardDelivery.objects.get_or_create(event=ev, target=TARGET, defaults={"next_attempt_at": now})
        made += int(created)
    return made


def prune(now=None):
    """Delete stored raw events past retention once Growwex processed them AND every n8n delivery is resolved
    (delivered or explicitly discarded). Pending, failed and unconfirmed deliveries are never pruned, so they stay inspectable
    and resendable."""
    cut = (now or timezone.now()) - timedelta(days=retention_days())
    qs = WhatsAppRawEvent.objects.filter(received_at__lt=cut, local_status="done").exclude(
        deliveries__status__in=["pending", "failed", "unconfirmed"])
    n = qs.delete()[0]
    # The idempotency ledger also parks status updates for messages Growwex did not send (for example the lead WhatsApps that
    # n8n sends through its own WhatsApp node); without a limit it would grow forever. Meta re-deliveries arrive within days.
    WhatsAppWebhookEvent.objects.filter(created_at__lt=(now or timezone.now()) - timedelta(days=ledger_days())).delete()
    return n


def retry_failed(now=None):
    """Administrator action: give failed/unconfirmed deliveries a fresh set of attempts."""
    n = WhatsAppForwardDelivery.objects.filter(status__in=["failed", "unconfirmed"]).update(
        status="pending", attempts=0, next_attempt_at=now or timezone.now(), last_error="")
    if n and forwarding_problem() == "":
        kick()
    return n


def discard_pending(now=None):
    """Administrator action (explicit confirmation in the view): stop waiting for deliveries that will never be forwarded,
    e.g. after switching to WHATSAPP_FORWARDING=off. Rows are kept with status 'discarded' (not deleted); prune removes the
    raw bytes later."""
    return WhatsAppForwardDelivery.objects.filter(status="pending").update(status="discarded", last_error="discarded by an administrator")


def cutover_readiness(request=None):
    """Is it safe for Meta to verify (and switch to) this webhook right now?"""
    cfg = service.get_config()
    try:
        secret = service.get_secret(cfg, "app_secret") if cfg else ""
    except crypto.SecretDecryptError:
        secret = ""
    blockers = forwarder.cutover_blockers(bool(secret), mode(), target_problem(request), forwarder.token_problem(gateway_token()))
    return {"ready": not blockers, "blockers": blockers, "mode": mode(),
            "previously_verified": bool(cfg and cfg.webhook_verified_at)}


def stats():
    counts = dict(WhatsAppForwardDelivery.objects.values_list("status").annotate(n=Count("pk")))
    last = WhatsAppForwardDelivery.objects.aggregate(t=Max("delivered_at"))["t"]
    oldest = WhatsAppForwardDelivery.objects.filter(status="pending").order_by("created_at").first()
    problem = forwarding_problem()
    state = forwarder.forward_state(mode(), problem)
    readiness = cutover_readiness()
    tp = forwarder.token_problem(gateway_token())
    beat = last_heartbeat()
    pending_n = counts.get("pending", 0)
    def row(d):
        return {"id": d.pk, "status": d.status, "attempts": d.attempts, "http": d.last_http_status or "",
                "error": d.last_error, "when": timezone.localtime(d.created_at).strftime("%d %b %Y, %H:%M")}
    return {"state": state, "configured": state == "active", "mode": mode(),
            "problem": "" if problem in ("", forwarder.NOT_CONFIGURED) else problem,
            "host": (urlsplit(forward_url()).hostname or "") if forward_url() else "",
            "pending": counts.get("pending", 0), "delivered": counts.get("delivered", 0),
            "unconfirmed": counts.get("unconfirmed", 0), "failed": counts.get("failed", 0), "discarded": counts.get("discarded", 0), "skipped": counts.get("skipped", 0),
            "waiting_for_config": state in ("waiting", "misconfigured") and counts.get("pending", 0) > 0,
            "last_delivered": timezone.localtime(last).strftime("%d %b %Y, %H:%M") if last else "",
            "oldest_pending": timezone.localtime(oldest.created_at).strftime("%d %b %Y, %H:%M") if oldest else "",
            "local_failed": WhatsAppRawEvent.objects.filter(local_status="failed").count(),
            "recent_failures": [row(d) for d in WhatsAppForwardDelivery.objects.filter(status__in=["failed", "unconfirmed"]).order_by("-created_at")[:10]],
            "gateway_auth": "configured" if tp == "" else "missing" if tp == forwarder.NOT_CONFIGURED else "invalid",
            "dispatcher_last_run": timezone.localtime(beat).strftime("%d %b %Y, %H:%M") if beat else "",
            "dispatcher_stale": bool(pending_n and (beat is None or timezone.now() - beat > STALE_AFTER)),
            "readiness": readiness, "retention_days": retention_days()}
