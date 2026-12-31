"""
Device-token JSON API for the Growwex Caller app, ADDITIVE to /api/calling/sync/ (v2 is untouched).

  GET  /api/calling/v3/capabilities/          what this server will accept (recording / AI), no secrets
  GET  /api/calling/v3/lookup/?phone=         caller identification + actionable follow-up for THIS staff member's records
  GET  /api/calling/v3/followup/?phone=       only the follow-up block
  POST /api/calling/v3/events/                call started / ringing / ended (idempotent by client_event_id)
  POST /api/calling/v3/consent/               recording consent granted / withdrawn on this device
  POST /api/calling/v3/recordings/            multipart upload of a recording the phone is allowed to make
  GET  /api/calling/v3/recordings/<id>/       recording metadata (never the audio)
  POST /api/calling/v3/transcripts/           transcript produced on the device for one of its calls
  GET  /api/calling/v3/call-status/?external_call_id=   lead/contact association, AI status, summary

Every endpoint: Bearer device token (organisation derived from the token only), per-device rate limit, JSON validation, ownership
checks against the paired staff member, no phone numbers / tokens / transcripts in logs, ``Cache-Control: no-store``.
"""
import datetime
import json
import logging
from functools import wraps

from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from crm.calling_api import _bearer_token, _error, _parse_epoch_ms, _unauthorized
from crm.models import (CallAttempt, CallAudit, CallInsight, CallRecord, CallRecording, CallSummary, CallTranscript, CallDevice,
                        RecordingConsent, normalize_phone)
from tenancy.apikeys import device_org
from tenancy.throttle import client_ip

from . import config, matching, pipeline, ratelimit, recordings

logger = logging.getLogger("crm.smartcalls")

MAX_TRANSCRIPT_CHARS = 60_000
EVENT_KINDS = ("started", "ringing", "ended")


def _json(payload, status=200):
    resp = JsonResponse(payload, status=status)
    resp["Cache-Control"] = "no-store"
    return resp


def device_endpoint(scope):
    """csrf-exempt + organisation from the device token + authentication + rate limit + generic 500."""
    def deco(view):
        @csrf_exempt
        @device_org
        @wraps(view)
        def wrapped(request, *a, **kw):
            device = CallDevice.authenticate(_bearer_token(request))
            if device is None:
                return _unauthorized()
            allowed, retry_after = ratelimit.hit(device.pk, scope)
            if not allowed:
                resp = _json({"success": False, "message": "Too many requests. Please slow down.", "retry_after": retry_after}, 429)
                resp["Retry-After"] = str(retry_after)
                return resp
            request.device = device
            try:
                return view(request, *a, **kw)
            except Exception:  # noqa: BLE001 - never leak internals or call data to the phone
                logger.exception("[SMARTCALL API] %s failed device=%s", view.__name__, device.pk)
                return _json({"success": False, "message": "The server could not process this request. Please retry."}, 500)
        return wrapped
    return deco


def _body(request):
    try:
        data = json.loads(request.body or "{}")
    except (ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _own_call(device, external_call_id):
    ext = str(external_call_id or "").strip()[:150]
    if not ext:
        return None
    return CallRecord.objects.filter(external_call_id=ext, staff_id=device.staff_id).select_related("lead", "contact").first()


# ------------------------------------------------------------------ capabilities / lookup
@require_GET
@device_endpoint("status")
def capabilities(request):
    caps = config.capabilities()
    consent = RecordingConsent.active_for(request.device.staff_id)
    caps["recording"]["consent_granted"] = consent is not None
    return _json({"success": True, **caps})


@require_GET
@device_endpoint("lookup")
def lookup(request):
    result = matching.lookup(request.device.staff, request.GET.get("phone", ""))
    if result is None:
        return _json({"success": False, "message": "A valid phone number is required."}, 400)
    return _json({"success": True, **result})


@require_GET
@device_endpoint("lookup")
def followup(request):
    result = matching.lookup(request.device.staff, request.GET.get("phone", ""))
    if result is None:
        return _json({"success": False, "message": "A valid phone number is required."}, 400)
    keys = ("match", "id", "display_id", "name", "assigned_staff", "followup")
    return _json({"success": True, **{k: result.get(k) for k in keys if k in result}})


# ------------------------------------------------------------------ call events
def attempt_snapshot(staff, phone):
    """Link target + the ACTIONABLE follow-up for this staff member's number, as fields for a CallAttempt."""
    kind, obj, _extra = matching.find(staff, phone)
    fields = {"lead": None, "contact": None, "followup_due_date": None, "followup_due_time": None, "followup_purpose": ""}
    if obj is None:
        return fields
    fields["lead" if kind == "lead" else "contact"] = obj
    block = matching.followup_block(obj)
    if block:
        fields["followup_due_date"] = obj.next_followup_date
        fields["followup_due_time"] = obj.next_followup_time
        fields["followup_purpose"] = block["purpose"]
    return fields


@require_POST
@device_endpoint("events")
def events(request):
    data = _body(request)
    if data is None:
        return _json({"success": False, "message": "Request body must be a JSON object."}, 400)
    event_id = str(data.get("client_event_id") or "").strip()
    kind = str(data.get("event") or "").strip()
    phone = str(data.get("phone_number") or "")[:20]
    if not event_id or len(event_id) > 64 or kind not in EVENT_KINDS:
        return _json({"success": False, "message": "client_event_id and a valid event are required."}, 400)
    at = _parse_epoch_ms(data.get("at")) or timezone.now()
    now = timezone.now()
    if at > now + datetime.timedelta(minutes=10) or at < now - datetime.timedelta(days=2):
        at = now      # a wrong phone clock must not place an attempt in the far past / future
    direction = data.get("direction") if data.get("direction") in ("outgoing", "incoming") else ""
    staff = request.device.staff

    attempt = CallAttempt.objects.filter(client_event_id=event_id).first()
    if attempt is not None and attempt.staff_id != staff.pk:
        return _json({"success": False, "message": "Unknown event."}, 404)
    if attempt is None:
        if len(normalize_phone(phone)) < matching.MIN_DIGITS:
            return _json({"success": False, "message": "A valid phone number is required."}, 400)
        fields = attempt_snapshot(staff, phone)
        try:
            with transaction.atomic():
                attempt = CallAttempt.objects.create(
                    staff=staff, channel=CallAttempt.CHANNEL_NATIVE, source="android", direction=direction,
                    phone_normalized=normalize_phone(phone), client_event_id=event_id, initiated_at=at, **fields)
        except IntegrityError:
            attempt = CallAttempt.objects.get(client_event_id=event_id)
    if kind == "ended" and attempt.ended_at is None:
        CallAttempt.objects.filter(pk=attempt.pk, ended_at__isnull=True).update(ended_at=max(at, attempt.initiated_at))
    return _json({"success": True, "attempt_id": attempt.pk, "linked": attempt.call_record_id is not None,
                  "match": "lead" if attempt.lead_id else ("contact" if attempt.contact_id else "unknown")}, 201)


# ------------------------------------------------------------------ consent
@require_POST
@device_endpoint("consent")
def consent(request):
    data = _body(request)
    if data is None or not isinstance(data.get("granted"), bool):
        return _json({"success": False, "message": "granted (true/false) is required."}, 400)
    staff_id = request.device.staff_id
    latest = RecordingConsent.objects.filter(staff_id=staff_id).order_by("-created_at", "-id").first()
    granted = data["granted"]
    if granted and str(data.get("disclosure_version") or "") != config.DISCLOSURE_VERSION:
        return _json({"success": False, "message": "The disclosure shown is out of date.", "code": "disclosure_outdated",
                      "disclosure_version": config.DISCLOSURE_VERSION}, 409)
    if latest is None or latest.granted != granted:        # a repeat of the current state adds nothing (idempotent)
        RecordingConsent.objects.create(staff_id=staff_id, device=request.device, granted=granted,
                                        disclosure_version=config.DISCLOSURE_VERSION)
        recordings.audit("consent_granted" if granted else "consent_withdrawn", actor=request.device.staff,
                         ip=client_ip(request), detail=f"v={config.DISCLOSURE_VERSION}")
    return _json({"success": True, "granted": granted, "disclosure_version": config.DISCLOSURE_VERSION})


# ------------------------------------------------------------------ recordings
@require_POST
@device_endpoint("upload")
def upload_recording(request):
    f = request.FILES.get("file")
    ext_id = request.POST.get("external_call_id", "")
    if f is None or not ext_id:
        return _json({"success": False, "message": "external_call_id and file are required."}, 400)
    if f.size > config.max_recording_bytes():
        return _json({"success": False, "code": "too_large", "message": "The recording is larger than the allowed size."}, 413)
    call = _own_call(request.device, ext_id)
    if call is None:
        # not synced yet (or not this staff member's): the phone syncs first and retries; nothing is stored
        return _json({"success": False, "code": "call_not_synced", "message": "That call is not in the CRM yet."}, 404)
    try:
        duration = int(request.POST.get("duration_seconds") or 0)
    except ValueError:
        duration = 0
    informed = str(request.POST.get("customer_informed", "")).lower() in ("1", "true", "yes")
    try:
        rec, created = recordings.store(
            call=call, staff=request.device.staff, consent=RecordingConsent.active_for(request.device.staff_id),
            data=f.read(), sha256_claimed=request.POST.get("sha256", ""), mime=request.POST.get("mime_type") or f.content_type,
            duration=duration, source=request.POST.get("source", "oem_dialer"), customer_informed=informed,
            actor=request.device.staff, ip=client_ip(request))
    except recordings.UploadRefused as exc:
        return _json({"success": False, "code": exc.code, "message": exc.message}, exc.status)
    if created and config.ai_enabled():
        pipeline.enqueue(call.pk)
    return _json({"success": True, "recording_id": rec.pk, "duplicate": not created, "retention_until": rec.retention_until.isoformat()},
                 201 if created else 200)


@require_GET
@device_endpoint("status")
def recording_meta(request, recording_id):
    rec = CallRecording.objects.filter(pk=recording_id, call__staff_id=request.device.staff_id).select_related("call").first()
    if rec is None:
        return _json({"success": False, "message": "Not found."}, 404)
    return _json({"success": True, "recording_id": rec.pk, "external_call_id": rec.call.external_call_id, "status": rec.status,
                  "size_bytes": rec.size_bytes, "duration_seconds": rec.duration_seconds, "source": rec.source,
                  "retention_until": rec.retention_until.isoformat() if rec.retention_until else ""})


# ------------------------------------------------------------------ transcripts / status
@require_POST
@device_endpoint("transcript")
def upload_transcript(request):
    data = _body(request)
    if data is None:
        return _json({"success": False, "message": "Request body must be a JSON object."}, 400)
    text = str(data.get("text") or "").strip()
    if not text:
        return _json({"success": False, "message": "text is required."}, 400)
    if len(text) > MAX_TRANSCRIPT_CHARS:
        return _json({"success": False, "code": "too_large", "message": "Transcript is too long."}, 413)
    if RecordingConsent.active_for(request.device.staff_id) is None or not config.recording_enabled():
        return _json({"success": False, "code": "consent_required", "message": "Recording consent is not active."}, 403)
    call = _own_call(request.device, data.get("external_call_id"))
    if call is None:
        return _json({"success": False, "code": "call_not_synced", "message": "That call is not in the CRM yet."}, 404)
    _t, created = CallTranscript.objects.get_or_create(
        call=call, defaults={"text": text, "language": str(data.get("language") or "")[:20], "source": "device", "provider": "device"})
    if created and config.ai_enabled():
        pipeline.enqueue(call.pk)
    return _json({"success": True, "duplicate": not created}, 201 if created else 200)


@require_GET
@device_endpoint("status")
def call_status(request):
    call = _own_call(request.device, request.GET.get("external_call_id"))
    if call is None:
        return _json({"success": False, "message": "Not found."}, 404)
    summary = CallSummary.objects.filter(call=call).first()
    ins = CallInsight.objects.filter(call=call).first()
    return _json({
        "success": True, "external_call_id": call.external_call_id,
        "association": {"match": "lead" if call.lead_id else ("contact" if call.contact_id else "unknown"),
                        "id": call.lead_id or call.contact_id},
        "ai_status": ins.ai_status if ins else CallInsight.AI_NONE, "ai_error_code": ins.ai_error_code if ins else "",
        "recording_available": call.recordings.filter(status=CallRecording.STATUS_STORED).exists(),
        "next_action": ins.next_action if ins else "",
        "summary": None if summary is None else {
            "text": summary.display_text, "ai_generated": summary.origin == CallSummary.ORIGIN_AI,
            "edited": summary.is_edited, "language": summary.language},
    })
