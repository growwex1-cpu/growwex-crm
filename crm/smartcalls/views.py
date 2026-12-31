"""
CRM (browser) side of smart calling: Call / WhatsApp attempt, Call History panel, recording playback, summary correction,
transcript page and the admin settings page. Every view starts from the viewer's ALREADY-authorised records
(crm.access.visible_leads / visible_contacts); nothing here can reach another staff member's private lead.

Who may do what
  * see a call's metadata + summary ........ anyone who can see the lead / contact it belongs to (same as the activity timeline);
  * listen / download / read the transcript . the staff member who made the call, admins, and roles holding "View ALL staff call logs";
  * correct the summary ..................... the staff member who made the call, or anyone who may edit that lead / contact;
  * delete a recording ...................... the staff member who made the call, or an admin.
"""
import datetime
import logging
import re

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Exists, OuterRef, Prefetch
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from crm import access, filters, followups as fu_rules
from crm.decorators import permission_required
from crm.models import (CallAttempt, CallInsight, CallRecord, CallRecording, CallSummary, CallTranscript, normalize_phone, user_label)
from crm.settings_store import set_setting
from tenancy.throttle import client_ip

from . import config, links, matching, pipeline, recordings

logger = logging.getLogger("crm.smartcalls")


# ------------------------------------------------------------------ permissions
def can_hear(user, call):
    """Audio + transcript: the call's own staff member, admins, and roles with 'View ALL staff call logs'."""
    return bool(user.is_authenticated and (call.staff_id == user.pk or access.is_admin(user) or access.has_perm(user, "calling_view_all")))


def can_edit_summary(user, call):
    if call.staff_id == user.pk or access.is_admin(user):
        return True
    if call.lead_id:
        lead = access.visible_leads(user).filter(pk=call.lead_id).first()
        return bool(lead and access.can_edit_lead(user, lead))
    if call.contact_id:
        contact = access.visible_contacts(user).filter(pk=call.contact_id).first()
        return bool(contact and access.can_edit_contact(user, contact))
    return False


def _visible_call_or_404(user, call_id):
    call = CallRecord.objects.select_related("lead", "contact", "staff").filter(pk=call_id).first()
    if call is None:
        raise Http404("Call not found")
    ok = call.staff_id == user.pk or access.is_admin(user)
    if not ok and call.lead_id:
        ok = access.visible_leads(user).filter(pk=call.lead_id).exists()
    if not ok and call.contact_id:
        ok = access.visible_contacts(user).filter(pk=call.contact_id).exists()
    if not ok:
        raise Http404("Call not found")          # not-visible looks exactly like non-existent
    return call


def _safe_next(request, fallback="dashboard"):
    nxt = request.POST.get("next") or request.GET.get("next") or ""
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return nxt
    return None


# ------------------------------------------------------------------ Call / WhatsApp attempt
@permission_required("leads_view", "leads_view_all", "contacts_view", "contacts_view_all")
@require_POST
def attempt(request, kind, pk):
    """
    Record that the user pressed Call or WhatsApp Call on a record they can see. This is an INTENT record: it does not create a
    CallRecord and never marks anything completed. The dialer / WhatsApp is opened by the browser through the link itself.
    """
    if kind == "lead":
        obj = access.get_visible_lead_or_404(request.user, pk)
        phone = obj.contact_number
    elif kind == "contact":
        obj = access.get_visible_contact_or_404(request.user, pk)
        phone = obj.phone
    else:
        raise Http404("Unknown record type")
    channel = request.POST.get("channel", "call")
    if channel not in ("call", "whatsapp"):
        return JsonResponse({"ok": False, "message": "Unknown channel."}, status=400)
    href = links.tel_href(phone) if channel == "call" else links.whatsapp_href(phone)
    if href is None:
        return JsonResponse({"ok": False, "message": "This record has no usable number for that action."}, status=422)
    block = matching.followup_block(obj)
    CallAttempt.objects.create(
        staff=request.user, lead=obj if kind == "lead" else None, contact=obj if kind == "contact" else None,
        channel=channel, source="web",
        status=CallAttempt.STATUS_INITIATED if channel == "call" else CallAttempt.STATUS_CHAT_OPENED,
        phone_normalized=normalize_phone(phone),
        followup_due_date=obj.next_followup_date if block else None,
        followup_due_time=obj.next_followup_time if block else None,
        followup_purpose=block["purpose"] if block else "")
    return JsonResponse({"ok": True, "channel": channel, "href": href})


# ------------------------------------------------------------------ Call History panel
_DIRECTIONS = dict(CallRecord.DIRECTION_CHOICES)
_STATUSES = dict(CallRecord.STATUS_CHOICES)


def _parse_date(raw):
    try:
        return datetime.date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


def apply_filters(qs, params):
    """Narrow an already-authorised CallRecord queryset. Unknown / malformed values are ignored, never errors."""
    d_from, d_to = _parse_date(params.get("date_from")), _parse_date(params.get("date_to"))
    tz = timezone.get_current_timezone()
    if d_from:
        qs = qs.filter(started_at__gte=timezone.make_aware(datetime.datetime.combine(d_from, datetime.time.min), tz))
    if d_to:
        qs = qs.filter(started_at__lt=timezone.make_aware(datetime.datetime.combine(d_to + datetime.timedelta(days=1), datetime.time.min), tz))
    staff = params.get("staff", "")
    if staff.isdigit():
        qs = qs.filter(staff_id=int(staff))
    if params.get("direction") in _DIRECTIONS:
        qs = qs.filter(direction=params["direction"])
    if params.get("status") in _STATUSES:
        qs = qs.filter(status=params["status"])
    has_summary = Exists(CallSummary.objects.filter(call=OuterRef("pk")).exclude(generated_text="", edited_text=""))
    if params.get("summary") == "yes":
        qs = qs.filter(has_summary)
    elif params.get("summary") == "no":
        qs = qs.exclude(has_summary)
    has_rec = Exists(CallRecording.objects.filter(call=OuterRef("pk"), status=CallRecording.STATUS_STORED))
    if params.get("recording") == "yes":
        qs = qs.filter(has_rec)
    elif params.get("recording") == "no":
        qs = qs.exclude(has_rec)
    return qs


def _ins(call):
    """The call's CallInsight or None (plain synced calls have none)."""
    try:
        return call.insight
    except CallInsight.DoesNotExist:
        return None


def _card(call, user, obj_name, now):
    ins = _ins(call)
    summary = getattr(call, "summary", None) if hasattr(call, "summary") else None
    hear = can_hear(user, call)
    recs = list(getattr(call, "stored_recordings", []))
    fu_pending = False
    target = call.lead or call.contact
    if target is not None and ins is not None and ins.followup_due_date and fu_rules.is_actionable(target) \
            and target.next_followup_date == ins.followup_due_date:
        fu_pending = True
    return {
        "call": call, "ins": ins, "name": obj_name, "staff_name": user_label(call.staff),
        "summary": summary if summary is not None and summary.display_text else None,
        "recordings": recs if hear else [], "recording_exists": bool(recs), "can_hear": hear,
        "has_transcript": hasattr(call, "transcript"),
        "can_edit": can_edit_summary(user, call), "followup_pending": fu_pending,
        "followup_kind": "lead" if call.lead_id else "contact",
        "followup_target_id": call.lead_id or call.contact_id,
        "can_complete_followup": fu_pending and access.has_perm(user, "followups_complete") and (
            access.can_edit_lead(user, call.lead) if call.lead_id else access.can_edit_contact(user, call.contact)),
    }


def history_response(request, kind, obj):
    qs = CallRecord.objects.filter(**({"lead": obj} if kind == "lead" else {"contact": obj}))
    qs = apply_filters(qs, request.GET).select_related("staff", "lead", "contact", "summary", "transcript", "insight").prefetch_related(
        Prefetch("recordings", queryset=CallRecording.objects.filter(status=CallRecording.STATUS_STORED), to_attr="stored_recordings"),
    ).order_by("-started_at", "-id")
    page = filters.paginate(request, qs)
    name = obj.customer_name if kind == "lead" else obj.name
    now = timezone.now()
    cards = [_card(c, request.user, name, now) for c in page.object_list]
    show_staff = access.is_admin(request.user) or access.has_perm(request.user, "calling_view_all")
    staff_choices = []
    if show_staff:
        base = CallRecord.objects.filter(**({"lead": obj} if kind == "lead" else {"contact": obj}))
        ids = list(base.order_by().values_list("staff_id", flat=True).distinct())
        from django.contrib.auth import get_user_model
        staff_choices = [(u.pk, user_label(u)) for u in get_user_model().objects.filter(pk__in=ids)]
    keep = {k: request.GET.get(k, "") for k in ("date_from", "date_to", "staff", "direction", "status", "summary", "recording")}
    resp = render(request, "partials/lazy/call_history.html", {
        "cards": cards, "page": page, "kind": kind, "obj": obj, "filters": keep, "show_staff": show_staff,
        "staff_choices": staff_choices, "directions": CallRecord.DIRECTION_CHOICES, "statuses": CallRecord.STATUS_CHOICES,
        "any_filter": any(keep.values()), "next_url": request.get_full_path(),
    })
    resp["Cache-Control"] = "private, no-store"
    return resp


@permission_required("leads_view", "leads_view_all")
def lead_call_history(request, lead_id):
    return history_response(request, "lead", access.get_visible_lead_or_404(request.user, lead_id))


@permission_required("contacts_view", "contacts_view_all")
def contact_call_history(request, contact_id):
    return history_response(request, "contact", access.get_visible_contact_or_404(request.user, contact_id))


# ------------------------------------------------------------------ recordings, transcript
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


@permission_required("calling_view", "calling_view_all", "leads_view", "contacts_view", "leads_view_all", "contacts_view_all")
def recording_audio(request, recording_id):
    rec = CallRecording.objects.select_related("call").filter(pk=recording_id).first()
    if rec is None:
        raise Http404("Recording not found")
    call = _visible_call_or_404(request.user, rec.call_id)
    if not can_hear(request.user, call):
        recordings.audit("denied", actor=request.user, call=call, recording=rec, ip=client_ip(request), detail="playback")
        raise PermissionDenied("You can't listen to this recording.")
    if not rec.is_available:
        raise Http404("This recording has been deleted.")
    try:
        data = recordings.read_plaintext(rec)
    except Exception:  # noqa: BLE001 - missing object / wrong key: report plainly, never crash or leak details
        logger.exception("[SMARTCALL] recording %s could not be read", rec.pk)
        raise Http404("This recording could not be read.")
    download = request.GET.get("download") == "1"
    start, end, status = 0, len(data) - 1, 200
    m = _RANGE.match(request.headers.get("Range", "").strip())
    if m and not download and (m.group(1) or m.group(2)):
        if m.group(1):
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else end
        else:                                   # suffix range: last N bytes
            start = max(0, len(data) - int(m.group(2)))
        if start >= len(data) or start > end:
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{len(data)}"
            return resp
        end, status = min(end, len(data) - 1), 206
    if status == 200 or start == 0:             # one audit row per playback / download, not one per Range chunk
        recordings.audit("download" if download else "play", actor=request.user, call=call, recording=rec, ip=client_ip(request))
    resp = HttpResponse(data[start:end + 1], status=status, content_type=rec.mime_type)
    resp["Accept-Ranges"] = "bytes"
    if status == 206:
        resp["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
    resp["Content-Disposition"] = f'{"attachment" if download else "inline"}; filename="call-{call.pk}.{rec.mime_type.split("/")[-1]}"'
    resp["Cache-Control"] = "private, no-store"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp


@permission_required("calling_view", "calling_view_all", "leads_view", "contacts_view", "leads_view_all", "contacts_view_all")
@require_POST
def recording_delete(request, recording_id):
    rec = CallRecording.objects.select_related("call").filter(pk=recording_id).first()
    if rec is None:
        raise Http404("Recording not found")
    call = _visible_call_or_404(request.user, rec.call_id)
    if not (call.staff_id == request.user.pk or access.is_admin(request.user)):
        recordings.audit("denied", actor=request.user, call=call, recording=rec, ip=client_ip(request), detail="delete")
        raise PermissionDenied("Only the staff member who made the call, or an admin, can delete its recording.")
    if recordings.delete(rec, actor=request.user, ip=client_ip(request), reason="deleted by user"):
        messages.success(request, "Recording deleted.")
    return redirect(_safe_next(request) or "dashboard")


@permission_required("calling_view", "calling_view_all", "leads_view", "contacts_view", "leads_view_all", "contacts_view_all")
def call_transcript(request, call_id):
    call = _visible_call_or_404(request.user, call_id)
    if not can_hear(request.user, call):
        recordings.audit("denied", actor=request.user, call=call, ip=client_ip(request), detail="transcript")
        raise PermissionDenied("You can't read this transcript.")
    transcript = CallTranscript.objects.filter(call=call).first()
    if transcript is None:
        raise Http404("No transcript for this call.")
    recordings.audit("transcript_view", actor=request.user, call=call, ip=client_ip(request))
    resp = render(request, "calls/transcript.html", {"call": call, "transcript": transcript, "back": _safe_next(request)})
    resp["Cache-Control"] = "private, no-store"
    return resp


# ------------------------------------------------------------------ summary correction / manual notes
@permission_required("calling_view", "calling_view_all", "leads_view", "contacts_view", "leads_view_all", "contacts_view_all")
@require_POST
def summary_edit(request, call_id):
    """
    Staff correction. A generated summary is never overwritten: the correction is stored beside it (``edited_text``), an empty
    correction restores the original. With no AI summary at all, the text becomes a clearly labelled staff-written summary.
    """
    call = _visible_call_or_404(request.user, call_id)
    if not can_edit_summary(request.user, call):
        recordings.audit("denied", actor=request.user, call=call, ip=client_ip(request), detail="summary_edit")
        raise PermissionDenied("You can't edit this call's summary.")
    text = request.POST.get("summary_text", "").strip()[:2000]
    notes = request.POST.get("call_notes", "").strip()[:4000]
    next_action = request.POST.get("next_action", "").strip()[:500]
    summary = CallSummary.objects.filter(call=call).first()
    if summary is None and text:
        summary = CallSummary.objects.create(call=call, origin=CallSummary.ORIGIN_MANUAL, basis="notes")
    if summary is not None:
        if summary.origin == CallSummary.ORIGIN_MANUAL and not summary.generated_text:
            summary.edited_text = text            # a staff-written summary: the text IS the (first) version
        else:
            summary.edited_text = text if text != summary.generated_text else ""
        summary.edited_by, summary.edited_at = request.user, timezone.now()
        summary.save(update_fields=["edited_text", "edited_by", "edited_at"])
        if summary.display_text:
            pipeline._write_timeline_once(summary.pk)
    ins = pipeline.insight_for(call.pk)
    CallInsight.objects.filter(pk=ins.pk).update(call_notes=notes, next_action=next_action)
    recordings.audit("summary_edit", actor=request.user, call=call, ip=client_ip(request))
    messages.success(request, "Call summary saved.")
    return redirect(_safe_next(request) or "dashboard")


# ------------------------------------------------------------------ admin settings
@permission_required("calling_devices_manage")
def smart_settings(request):
    if request.method == "POST":
        set_setting("call_ai_enabled", request.POST.get("call_ai_enabled") == "on", request.user)
        set_setting("call_recording_enabled", request.POST.get("call_recording_enabled") == "on", request.user)
        try:
            days = max(1, min(3650, int(request.POST.get("call_recording_retention_days", "90"))))
        except ValueError:
            days = 90
        set_setting("call_recording_retention_days", days, request.user)
        cc = re.sub(r"\D", "", request.POST.get("default_country_code", "91"))[:4] or "91"
        set_setting("default_country_code", cc, request.user)
        messages.success(request, "Smart calling settings saved.")
        return redirect("smartcall_settings")
    return render(request, "calling/smart_settings.html", {
        "ai_enabled": config.ai_enabled(), "recording_enabled": config.recording_enabled(),
        "retention_days": config.retention_days(), "country_code": links.get_setting("default_country_code", "91"),
        "ai_configured": config.ai_configured(), "stt_configured": config.stt_configured(),
        "encryption_ready": config.encryption_ready(), "provider": config.ai_provider(),
        "active_page": "calling",
    })
