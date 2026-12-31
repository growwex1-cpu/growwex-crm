"""
Read/ack endpoints for the scheduled n8n automations (workflows/growwex_followup_reminders.json and
growwex_sync_health.json). Same X-N8N-API-KEY authentication as crm/api.py (constant-time, fails closed when the key
is not configured). No customer phone numbers or addresses leave the CRM: reminders carry name, lead id, requirement,
status and the due date only.

Duplicate prevention: n8n calls POST /api/automation/ack/ after it has really sent something; the (unique) key is
stored in AutomationLog, and the next GET leaves that item out. A retried or re-run schedule can therefore never send the
same reminder / alert twice.
"""
import hashlib
import json
from datetime import timedelta

from django.db import IntegrityError
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from tenancy.apikeys import api_key_org

from . import followups
from .api import _check_api_key, _error
from .models import AutomationLog, Lead, LeadSyncEvent, StaffProfile, user_label

MAX_ITEMS_PER_STAFF = 25
STUCK_AFTER_MINUTES = 30


def _unauthorized():
    return _error("Invalid or missing API key.", status=401)


def _stored_key(request, key):
    """AutomationLog.key is one global unique column, so an acknowledgement made by one organisation must not be visible to (or
    suppress the reminder of) another. Keys are namespaced by organisation when STORED. Growwex keeps its plain, existing keys so
    rows written before this change keep working and no reminder is repeated at deployment."""
    org = getattr(request, "organization", None)
    return key if org is None or org.slug == "growwex" else f"o{org.pk}:{key}"


def _reminder_key(day, user_id):
    return f"followup-reminder:{day.isoformat()}:{user_id}"


@csrf_exempt
@require_GET
@api_key_org
def followups_due(request):
    """Staff who still need today's reminder, with their due follow-ups (today and overdue)."""
    if not _check_api_key(request):
        return _unauthorized()
    today = timezone.localdate()
    qs = (Lead.objects.filter(followups.actionable_q(Lead), next_followup_date__lte=today, assigned_to__isnull=False,
                              assigned_to__is_active=True)
          .select_related("assigned_to").order_by("assigned_to_id", "next_followup_date", "next_followup_time"))
    by_user = {}
    for lead in qs.iterator():
        by_user.setdefault(lead.assigned_to_id, {"user": lead.assigned_to, "items": [], "total": 0})
        slot = by_user[lead.assigned_to_id]
        slot["total"] += 1
        if len(slot["items"]) < MAX_ITEMS_PER_STAFF:
            slot["items"].append({
                "lead_id": lead.display_id, "name": lead.customer_name, "requirement": lead.requirement,
                "status": lead.get_status_display(), "due_date": lead.next_followup_date.strftime("%d/%m/%Y"),
                "due_time": lead.next_followup_time.strftime("%H:%M") if lead.next_followup_time else "",
                "overdue": lead.next_followup_date < today,
            })
    stored = {_stored_key(request, _reminder_key(today, uid)): _reminder_key(today, uid) for uid in by_user}
    already = {stored[k] for k in AutomationLog.objects.filter(key__in=list(stored)).values_list("key", flat=True)}
    staff = []
    for uid, slot in by_user.items():
        user = slot["user"]
        profile = getattr(user, "staff_profile", None)
        if not user.email or (profile is not None and (profile.status != StaffProfile.STATUS_ACTIVE)):
            continue
        key = _reminder_key(today, uid)
        if key in already:
            continue
        staff.append({"ack_key": key, "kind": "followup_reminder", "staff_id": uid, "name": user_label(user),
                      "email": user.email, "total": slot["total"], "shown": len(slot["items"]), "items": slot["items"]})
    return JsonResponse({"ok": True, "date": today.isoformat(), "count": len(staff), "staff": staff})


@csrf_exempt
@require_GET
@api_key_org
def sync_health(request):
    """Is the Lead -> Google Sheets sync healthy? Returns an alert only when something needs a human."""
    if not _check_api_key(request):
        return _unauthorized()
    now = timezone.now()
    failed = LeadSyncEvent.objects.filter(status=LeadSyncEvent.FAILED)
    stuck = LeadSyncEvent.objects.filter(status=LeadSyncEvent.PENDING, next_attempt_at__lte=now - timedelta(minutes=STUCK_AFTER_MINUTES))
    rows = list(failed.order_by("-id").values("lead_reference_id", "attempts", "last_error")[:20])
    failed_count, stuck_count = failed.count(), stuck.count()
    for r in rows:
        r["last_error"] = (r["last_error"] or "")[:160]
    fingerprint = hashlib.sha256(json.dumps(sorted(failed.values_list("pk", flat=True)[:500]) + [stuck_count // 10]).encode()).hexdigest()[:16]
    ack_key = f"sync-health:{now.strftime('%Y-%m-%d')}:{fingerprint}"
    needs_alert = bool(failed_count or stuck_count) and not AutomationLog.objects.filter(key=_stored_key(request, ack_key)).exists()
    return JsonResponse({
        "ok": True, "needs_alert": needs_alert, "failed": failed_count, "stuck_pending": stuck_count,
        "ack_key": ack_key, "kind": "sync_health", "sample": rows,
    })


@csrf_exempt
@require_POST
@api_key_org
def ack(request):
    """Idempotent 'I really sent this' marker. A repeat of the same key returns already=true and changes nothing."""
    if not _check_api_key(request):
        return _unauthorized()
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return _error("Body must be JSON.")
    key, kind = str(body.get("ack_key", "")).strip(), str(body.get("kind", "")).strip()
    if not (0 < len(key) <= 170) or not (0 < len(kind) <= 40):
        return _error("ack_key (<=170) and kind (<=40) are required.")
    if not key.startswith(("followup-reminder:", "sync-health:")):
        return _error("Unknown ack_key family.")
    try:
        _, created = AutomationLog.objects.get_or_create(key=_stored_key(request, key), defaults={"kind": kind, "detail": {"source": "n8n"}})
    except IntegrityError:          # two acks racing: the other one won, which is fine
        created = False
    return JsonResponse({"ok": True, "already": not created})
