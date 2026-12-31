"""
Recording -> speech-to-text -> transcript -> AI summary -> CRM timeline, as an idempotent, retrying background job.

Runs inside ONE organisation's context (the ``process_call_ai`` command wraps it in ``per_organization``), so every query here is
tenant-scoped. Call-log synchronisation never calls into this module: the sync only stores CallRecords, a recording upload merely flips
the call's insight row to pending, and a worker does the slow part later.

Idempotency
  * the claim is one conditional UPDATE (pending -> processing), so two workers never take the same call;
  * transcript and summary are OneToOne rows created with get_or_create, so a retry / double run never writes a second copy;
  * the timeline entry is created once, under a row lock, and remembered on the summary (``timeline_activity``).
Failure handling: transient errors back off (1, 5, 15, 30, 60 min) up to CALL_AI_MAX_ATTEMPTS and then become ``failed``; permanent
errors fail at once; a missing provider key is ``skipped`` (an administrator can requeue after configuring it). Only short codes are stored.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from crm.models import Activity, CallInsight, CallRecord, CallRecording, CallSummary, CallTranscript

from . import ai, config, recordings

logger = logging.getLogger("crm.smartcalls")

BACKOFF_MINUTES = (1, 5, 15, 30, 60)
STALE_PROCESSING_MINUTES = 20
TIMELINE_KIND = "call_summary"
TIMELINE_ACTOR = "Growwex AI"


def max_attempts():
    return max(1, int(getattr(settings, "CALL_AI_MAX_ATTEMPTS", 5)))


def insight_for(call_id):
    """The call's CallInsight row, created on first need (a plain synced call has none)."""
    obj, _ = CallInsight.objects.get_or_create(call_id=call_id)
    return obj


def enqueue(call_id):
    """Queue a call for processing. Only never-processed / skipped calls move; done, failed and running ones are left alone."""
    insight_for(call_id)
    return CallInsight.objects.filter(
        call_id=call_id, ai_status__in=[CallInsight.AI_NONE, CallInsight.AI_SKIPPED],
    ).update(ai_status=CallInsight.AI_PENDING, ai_next_attempt_at=None, ai_error_code="")


def requeue(statuses=(CallInsight.AI_FAILED, CallInsight.AI_SKIPPED)):
    """Operator action: give failed / skipped calls a fresh round (attempt counter reset)."""
    return CallInsight.objects.filter(ai_status__in=list(statuses)).filter(
        Q(call__recordings__status=CallRecording.STATUS_STORED) | Q(call__transcript__isnull=False),
    ).distinct().update(ai_status=CallInsight.AI_PENDING, ai_attempts=0, ai_next_attempt_at=None, ai_error_code="")


def reap_stale(now=None):
    """A worker that died mid-call leaves ``processing`` forever: put those back in the queue (the attempt stays counted)."""
    now = now or timezone.now()
    cutoff = now - timedelta(minutes=STALE_PROCESSING_MINUTES)
    return CallInsight.objects.filter(ai_status=CallInsight.AI_PROCESSING, ai_started_at__lt=cutoff).update(
        ai_status=CallInsight.AI_PENDING, ai_next_attempt_at=now)


def claim_one(now=None):
    """Atomically take one due job (pending -> processing). Returns the CallInsight (``.call`` is the CallRecord) or None."""
    now = now or timezone.now()
    ids = (CallInsight.objects.filter(ai_status=CallInsight.AI_PENDING)
           .filter(Q(ai_next_attempt_at__isnull=True) | Q(ai_next_attempt_at__lte=now))
           .order_by("ai_next_attempt_at", "id").values_list("pk", flat=True)[:10])
    for pk in ids:
        if CallInsight.objects.filter(pk=pk, ai_status=CallInsight.AI_PENDING).update(
                ai_status=CallInsight.AI_PROCESSING, ai_started_at=now, ai_attempts=F("ai_attempts") + 1):
            return CallInsight.objects.select_related("call", "call__lead", "call__contact", "call__staff").get(pk=pk)
    return None


def _finish(ins, status, code=""):
    CallInsight.objects.filter(pk=ins.pk).update(ai_status=status, ai_error_code=code[:40], ai_next_attempt_at=None)


def _retry_or_fail(ins, err):
    attempts = CallInsight.objects.filter(pk=ins.pk).values_list("ai_attempts", flat=True).first() or 1
    if err.transient and attempts < max_attempts():
        delay = BACKOFF_MINUTES[min(attempts - 1, len(BACKOFF_MINUTES) - 1)]
        CallInsight.objects.filter(pk=ins.pk).update(
            ai_status=CallInsight.AI_PENDING, ai_error_code=err.code[:40],
            ai_next_attempt_at=timezone.now() + timedelta(minutes=delay))
        return CallInsight.AI_PENDING
    _finish(ins, CallInsight.AI_FAILED, err.code)
    return CallInsight.AI_FAILED


def _context(call, ins):
    obj = call.lead or call.contact
    if obj is None:
        return {}
    return {
        "requirement": getattr(obj, "requirement", ""),
        "followup_purpose": ins.followup_purpose,
        "direction": call.direction,
    }


def _ensure_transcript(call):
    """Existing transcript, or speech-to-text of the stored recording. Raises AIError. Returns the transcript or None (no source)."""
    existing = CallTranscript.objects.filter(call=call).first()
    if existing is not None:
        return existing
    rec = call.recordings.filter(status=CallRecording.STATUS_STORED).order_by("-created_at").first()
    if rec is None:
        return None
    audio = recordings.read_plaintext(rec)
    text, language = ai.transcribe(audio, filename=f"call-{call.pk}", mime=rec.mime_type)
    transcript, _ = CallTranscript.objects.get_or_create(
        call=call, defaults={"text": text, "language": language, "source": "stt", "provider": "stt"})
    return transcript


def _write_timeline_once(summary_id):
    """Exactly one timeline entry per summary, even if this runs twice concurrently or after a retry."""
    with transaction.atomic():
        summary = CallSummary.objects.select_for_update().select_related("call").get(pk=summary_id)
        if summary.timeline_activity_id:
            return None
        call = summary.call
        if not (call.lead_id or call.contact_id):
            return None
        text = summary.display_text.strip().replace("\n", " ")
        when = timezone.localtime(call.started_at).strftime("%d %b, %I:%M %p")
        label = "AI summary" if summary.origin == CallSummary.ORIGIN_AI else "Call note"
        act = Activity.objects.create(
            lead_id=call.lead_id, contact_id=call.contact_id, kind=TIMELINE_KIND, actor=None, actor_name=TIMELINE_ACTOR,
            message=f"{label} ({when}): {text}"[:500])
        summary.timeline_activity = act
        summary.save(update_fields=["timeline_activity"])
        return act


def process_call(ins):
    """Process one CLAIMED job (a CallInsight). Returns the resulting ai_status. Never raises for provider problems."""
    call = ins.call
    try:
        if not config.ai_enabled():
            _finish(ins, CallInsight.AI_SKIPPED, "ai_disabled")
            return CallInsight.AI_SKIPPED
        if CallSummary.objects.filter(call=call).exclude(generated_text="").exists():
            _finish(ins, CallInsight.AI_DONE)          # idempotent: already summarised
            return CallInsight.AI_DONE
        transcript = _ensure_transcript(call)
        if transcript is None:
            _finish(ins, CallInsight.AI_SKIPPED, "no_source")   # nothing real to summarise: never invent a summary
            return CallInsight.AI_SKIPPED
        data = ai.summarise(transcript.text, _context(call, ins))
        with transaction.atomic():
            summary, _ = CallSummary.objects.get_or_create(call=call, defaults={"origin": CallSummary.ORIGIN_AI})
            if not summary.generated_text:
                summary.generated_text = ai.short_text(data)
                summary.generated_data = data
                summary.language = data.get("language", "")
                summary.provider = ai.provider_name()[:40]
                summary.model_name = ai.model_name()[:80]
                summary.basis = "transcript"
                summary.generated_at = timezone.now()
                summary.save()
            if data.get("next_action"):
                CallInsight.objects.filter(pk=ins.pk, next_action="").update(next_action=data["next_action"][:500])
        _write_timeline_once(summary.pk)
        _finish(ins, CallInsight.AI_DONE)
        return CallInsight.AI_DONE
    except ai.AIError as err:
        if err.code in ("ai_not_configured", "stt_not_configured"):
            _finish(ins, CallInsight.AI_SKIPPED, err.code)
            return CallInsight.AI_SKIPPED
        status = _retry_or_fail(ins, err)
        logger.warning("[SMARTCALL] ai call=%s code=%s -> %s", call.pk, err.code, status)
        return status
    except Exception:  # noqa: BLE001 - one bad call must not stop the queue; the traceback holds no call content
        logger.exception("[SMARTCALL] unexpected failure call=%s", call.pk)
        return _retry_or_fail(ins, ai.AIError("internal", transient=True))


def run_once(limit=20, now=None):
    """Drain up to ``limit`` due calls for the CURRENT organisation. Returns a dict of outcome counts."""
    reap_stale(now)
    counts = {}
    for _ in range(limit):
        ins = claim_one(now)
        if ins is None:
            break
        status = process_call(ins)
        counts[status] = counts.get(status, 0) + 1
    return counts
