"""Executes BackgroundJob rows (bulk assign / reassign / transfer / status / follow-up / delete)."""
import datetime
import logging

from django.conf import settings
from django.contrib.auth.models import User
from django.db.models import Q
from django.http import QueryDict
from django.utils import timezone
from tenancy.access import org_users

from tenancy.context import platform_level

from . import cache_utils, filters, lead_sync, services
from .access import can_bulk, can_edit_all, visible_contacts, visible_leads
from .models import AssignmentHistory, Contact, Lead, Segment, user_label

logger = logging.getLogger("crm")

MODELS = {"lead": Lead, "contact": Contact}


def resolve_queryset(model_name, user, scope):
    """Rebuilds the authorized queryset for a bulk operation from the ACTING user."""
    if model_name == "lead":
        base, flt = visible_leads(user), filters.filter_leads
    else:
        base, flt = visible_contacts(user), filters.filter_contacts
    if scope.get("type") == "ids":
        ids = [int(i) for i in scope.get("ids", []) if str(i).isdigit()]
        return base.filter(pk__in=ids)
    if scope.get("type") == "batch":
        return base.filter(import_batch_id=int(scope["batch_id"]), **({"current_assigned_to__isnull": True} if scope.get("only_unassigned") else {}))
    params = QueryDict(scope.get("query", ""))
    return flt(base, params, user=user) if model_name == "lead" else flt(base, params)


def owned_only(model, qs, user):
    """Only someone who may edit ANY record of this kind (admin / *_edit_all) can act on records they don't own."""
    if can_edit_all(user, "lead" if model is Lead else "contact"):
        return qs
    return qs.filter(**({"assigned_to": user} if model is Lead else {"current_assigned_to": user}))


# ---------------------------------------------------------------- liveness (audit KM-029)
# A job is only a row in the database, so a restart of the web process leaves it "running" forever. These helpers
# make that visible and recoverable WITHOUT re-running anything: bulk transfers/deletes are not all idempotent, so
# an interrupted job is marked failed (with an honest message) and the admin decides whether to run it again.
STALL_SECONDS = 15 * 60                 # shown as "no progress" in the UI
REAP_MESSAGE = ("Interrupted: no progress was reported for %d minutes (the server was probably restarted or "
                "redeployed). Records handled before the interruption were already saved - check the result and "
                "run the action again only for what is left.")


def reap_after_seconds():
    return int(getattr(settings, "CRM_JOB_REAP_MINUTES", 60)) * 60


def is_stalled(job, now=None):
    """Queued/running with no heartbeat (or creation) for STALL_SECONDS."""
    from .models import BackgroundJob

    if job.status not in (BackgroundJob.STATUS_QUEUED, BackgroundJob.STATUS_RUNNING):
        return False
    last = job.heartbeat or job.created_at
    return bool(last and ((now or timezone.now()) - last).total_seconds() > STALL_SECONDS)


@platform_level
def reap_stalled(job_id=None, older_than_seconds=None, now=None, dry_run=False):
    """Marks queued/running jobs with no sign of life for `older_than_seconds` (default CRM_JOB_REAP_MINUTES = 60)
    as failed. One conditional UPDATE, so a job that finishes at the same moment is never overwritten. Returns the
    number of jobs affected (or that would be, with dry_run)."""
    from .models import BackgroundJob

    now = now or timezone.now()
    seconds = older_than_seconds if older_than_seconds is not None else reap_after_seconds()
    cutoff = now - datetime.timedelta(seconds=seconds)
    qs = BackgroundJob.objects.filter(status__in=[BackgroundJob.STATUS_QUEUED, BackgroundJob.STATUS_RUNNING]).filter(
        Q(heartbeat__lt=cutoff) | Q(heartbeat__isnull=True, created_at__lt=cutoff))
    if job_id is not None:
        qs = qs.filter(pk=job_id)
    if dry_run:
        return qs.count()
    n = qs.update(status=BackgroundJob.STATUS_FAILED, finished_at=now, error=REAP_MESSAGE % max(1, seconds // 60))
    if n:
        logger.warning("Marked %d stalled background job(s) as failed", n)
    return n


@platform_level
def claim_next_queued():
    """Worker mode: atomically take the oldest queued job (conditional UPDATE - two workers can never both get it)."""
    from .models import BackgroundJob

    from . import deferred

    for pk, kind in BackgroundJob.objects.filter(status=BackgroundJob.STATUS_QUEUED).order_by("created_at", "pk").values_list("pk", "kind")[:10]:
        if kind == "export" and not deferred.can_run_now():
            continue                                  # deferred work waits while the server is under pressure
        if BackgroundJob.objects.filter(pk=pk, status=BackgroundJob.STATUS_QUEUED).update(
                status=BackgroundJob.STATUS_RUNNING, heartbeat=timezone.now()):
            return pk
    return None


def execute_job(job_id):
    """Run a job INSIDE its own organisation: the context comes from the job row (never from the thread that started it),
    so inline calls, worker threads and the `run_jobs` process all behave the same."""
    from django.conf import settings

    from tenancy.context import organization_context, platform_scope
    from .models import BackgroundJob

    with platform_scope():
        org_id = BackgroundJob.all_orgs.filter(pk=job_id).values_list("organization_id", flat=True).first()
    if org_id is None:
        if getattr(settings, "TENANCY_MODE", "off") == "enforce":
            with platform_scope():
                BackgroundJob.all_orgs.filter(pk=job_id).update(
                    status=BackgroundJob.STATUS_FAILED, error="Job has no organisation; refused.", finished_at=timezone.now())
            return
        return _execute_job(job_id)
    with organization_context(org_id):
        return _execute_job(job_id)


def _execute_job(job_id):
    from .models import BackgroundJob

    job = BackgroundJob.objects.get(pk=job_id)
    job.status, job.heartbeat = BackgroundJob.STATUS_RUNNING, timezone.now()
    job.save(update_fields=["status", "heartbeat"])
    if job.kind == "export":
        # Deferred export (crm/deferred.py): read-only, records its own outcome on the job row.
        from . import deferred

        try:
            deferred.run(job)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Deferred export job %s failed", job.pk)
            BackgroundJob.objects.filter(pk=job.pk).update(
                status=BackgroundJob.STATUS_FAILED, error=f"{type(exc).__name__}: {str(exc)[:300]}", finished_at=timezone.now())
        return
    try:
        user = job.created_by
        p = job.params
        model = MODELS[p["model"]]
        if not can_bulk(user, job.kind, p["model"]):  # re-checked now: a permission revoked since the request stops the job
            raise PermissionError("You no longer have permission to run this bulk action.")
        qs = resolve_queryset(p["model"], user, p["scope"])
        qs = owned_only(model, qs, user)  # staff can only ever act on records they currently own
        pks = list(qs.order_by("pk").values_list("pk", flat=True))
        job.total = len(pks)
        job.save(update_fields=["total"])

        def progress(n):
            job.processed += n
            job.heartbeat = timezone.now()
            job.save(update_fields=["processed", "heartbeat"])

        result = {}
        if job.kind in ("assign", "reassign", "transfer"):
            staff = list(org_users().filter(pk__in=p["staff_ids"], staff_profile__status="active"))
            order = {int(i): n for n, i in enumerate(p["staff_ids"])}
            staff.sort(key=lambda u: order[u.pk])
            action = {"assign": AssignmentHistory.ACTION_ASSIGN, "reassign": AssignmentHistory.ACTION_REASSIGN,
                      "transfer": AssignmentHistory.ACTION_TRANSFER}[job.kind]
            plan = services.build_plan(p["method"], pks, staff, p)
            result = services.apply_plan(model, plan, user, action, p.get("reason", ""), progress)
            frm = ", ".join(f"{k} ({v:,})" for k, v in result["from"].items()) or "—"
            to = ", ".join(f"{k} ({v:,})" for k, v in result["to"].items()) or "—"
            audit_action = {
                ("assign", "lead"): "bulk_assignment", ("assign", "contact"): "bulk_assignment",
                ("reassign", "lead"): "bulk_reassignment", ("reassign", "contact"): "bulk_reassignment",
                ("transfer", "lead"): "bulk_transfer", ("transfer", "contact"): "bulk_transfer",
            }[(job.kind, p["model"])]
            services.log_audit(
                user, audit_action, f"{result['moved']:,} {p['model']}s {job.kind}ed",
                {"from": frm, "to": to, "method": p["method"], "moved": result["moved"], "reason": p.get("reason", "")},
                p["model"], "",
            )
        elif job.kind == "status":
            changed = services.bulk_set_status(model, pks, p["status"], user, progress)
            result = {"changed": changed}
            services.log_audit(user, "bulk_status_update", f"{changed:,} {p['model']}s set to {p['status']}",
                               {"status": p["status"], "changed": changed}, p["model"])
        elif job.kind == "followup":
            d = datetime.date.fromisoformat(p["date"])
            t = datetime.time.fromisoformat(p["time"]) if p.get("time") else None
            services.bulk_set_followup(model, pks, d, t, p.get("notes", ""), user, progress)
            result = {"updated": len(pks)}
            services.log_audit(user, "bulk_followup", f"Follow-up {d} set on {len(pks):,} {p['model']}s", {"date": p["date"]}, p["model"])
        elif job.kind == "add_to_segment":
            segment = Segment.objects.get(pk=p["segment_id"])
            added = services.bulk_add_to_segment(pks, segment, user, progress)
            result = {"added": added, "segment": segment.name}
        elif job.kind == "remove_from_segment":
            segment = Segment.objects.get(pk=p["segment_id"])
            removed = services.bulk_remove_from_segment(pks, segment, user, progress)
            result = {"removed": removed, "segment": segment.name}
        elif job.kind == "delete":
            # bulk_delete is atomic and writes its own detailed audit entry (selected / deleted /
            # protected / IDs) in the same transaction.
            outcome = services.bulk_delete(model, pks, user, progress)
            result = {"selected": outcome["selected"], "deleted": outcome["deleted"],
                      "protected": len(outcome["protected"]), "protected_ids": list(outcome["protected"])[:50],
                      "leads_detached": outcome["leads_detached"]}
        if p["model"] == "lead" and job.kind != "delete":
            lead_sync.schedule_drain()  # bulk paths queued their events; deliver them paced, off-request
        job.result, job.status = result, BackgroundJob.STATUS_DONE
    except Exception as exc:  # noqa: BLE001 — recorded on the job, never crashes the server
        logger.exception("Background job %s failed", job_id)
        job.status, job.error = BackgroundJob.STATUS_FAILED, str(exc)[:1000]
    job.finished_at = timezone.now()
    job.save()
    cache_utils.invalidate_reports()  # bulk paths use queryset.update(): no model signals fired
    cache_utils.bump("lead_sources"); cache_utils.bump("contact_sources")
