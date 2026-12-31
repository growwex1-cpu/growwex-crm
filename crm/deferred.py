"""
Bounded, durable deferred-work queue for lead / contact EXPORTS (the heavy read-only operation).

When the reliability manager is shedding load (crm/ops/actions.shed_state), an export is not refused: it is stored as a
BackgroundJob (kind "export") in the database and produced later, when pressure has eased - the user watches it on the
job page and downloads it from there. Nothing is silently dropped, and a request is never answered "success" before the
job is durably queued.

Safety
* Permissions are applied TWICE: at request time (can_export) and again when the file is built, using the requesting
  user's CURRENT visibility rules (access.visible_leads / visible_contacts) - a user who lost access gets a failed job,
  not a file. The stored file can only be downloaded by its creator or an admin (and only while can_export holds).
* Bounded: OPS_DEFERRED_MAX_QUEUE queued+running jobs overall, OPS_DEFERRED_PER_USER per user, OPS_DEFERRED_MAX_BYTES per
  stored file (compressed), OPS_DEFERRED_RETENTION_HOURS before the stored bytes are purged. When a bound is hit the
  request gets an explicit 503 + Retry-After (nothing was queued, nothing is lost: it is only a read).
* Recoverable: an export interrupted by a restart is re-queued up to OPS_DEFERRED_MAX_ATTEMPTS times (it is read-only,
  hence safe to repeat); other job kinds are never re-run automatically.
* Multi-instance: the queue, the claim (conditional UPDATE) and the pressure state (shared store) are all in the database.
* The file is kept in BackgroundJob.result (gzip + base64) - no filesystem is required, so it survives instance changes.
  Large result sets are better served by narrowing the filters (the size cap says so).
"""
import base64
import datetime
import gzip
import io
import logging
import threading

from tenancy.context import organization_context, platform_level
import time

from django.conf import settings
from django.http import QueryDict
from django.utils import timezone

from . import access, exports, filters, services
from .models import BackgroundJob
from .ops import actions, config, workload

logger = logging.getLogger("crm.deferred")
KIND = "export"


def enabled():
    return bool(config.get("OPS_DEFERRED_EXPORTS")) and not actions.kill_switch_on()


def should_defer(request):
    return enabled() and workload.should_defer_export(request, actions)


def can_run_now():
    """Deferred work starts only when pressure is off; during the gradual-recovery ramp it is admitted at the ramp rate."""
    state = actions.shed_state()
    if state is None:
        return True
    return state[0] == "recover" and workload.admit_fraction(state[1])


def _active():
    return BackgroundJob.objects.filter(kind=KIND, status__in=[BackgroundJob.STATUS_QUEUED, BackgroundJob.STATUS_RUNNING])


def enqueue(user, model_name, fmt, query):
    """(job, None) or (None, reason). The row is committed before this returns, so a 'queued' answer is truthful."""
    active = _active()
    if active.count() >= int(config.get("OPS_DEFERRED_MAX_QUEUE")):
        return None, "The export queue is full right now."
    if active.filter(created_by=user).count() >= int(config.get("OPS_DEFERRED_PER_USER")):
        return None, "You already have exports waiting; please wait for them to finish."
    job = BackgroundJob.objects.create(
        kind=KIND, title=f"{model_name.title()} export ({fmt})", status=BackgroundJob.STATUS_QUEUED, created_by=user,
        params={"model": model_name, "fmt": fmt, "query": query[:2000], "_attempts": 0})
    services.log_audit(user, "export_queued", f"{model_name.title()} export ({fmt}) queued: the server is busy",
                       {"job_id": job.pk, "query": query[:300]}, model_name, job.pk)
    return job, None


def _fail(job, message):
    BackgroundJob.objects.filter(pk=job.pk).update(
        status=BackgroundJob.STATUS_FAILED, error=message, finished_at=timezone.now())


def run(job):
    """Builds the file for a queued export job. Called from jobs.execute_job; records its own outcome on the job row."""
    user = job.created_by
    profile = getattr(user, "staff_profile", None) if user is not None else None
    if user is None or not user.is_active or (profile is not None and not profile.is_account_active):
        return _fail(job, "The account that requested this export is no longer active.")
    p = job.params or {}
    model_name, fmt = p.get("model"), ("xlsx" if p.get("fmt") == "xlsx" else "csv")
    if model_name not in ("lead", "contact"):
        return _fail(job, "Unknown export type.")
    if not access.can_export(user, model_name):      # per-kind RBAC (leads_export / contacts_export), re-checked at build time
        return _fail(job, "Export is not enabled for your role.")
    query = QueryDict(p.get("query", ""))
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
    if model_name == "lead":
        qs = filters.filter_leads(access.visible_leads(user).select_related("reference_by", "assigned_to"), query, user=user)
        base, columns = f"growwex-leads-{stamp}", exports.lead_columns()
    elif model_name == "contact":
        qs = filters.filter_contacts(access.visible_contacts(user).select_related(
            "reference_by", "current_assigned_to", "import_batch"), query)
        base, columns = f"growwex-contacts-{stamp}", exports.contact_columns()
    else:
        return _fail(job, "Unknown export type.")
    cap = int(config.get("OPS_DEFERRED_MAX_BYTES"))
    resp = exports.export_queryset(qs, columns, fmt, base)
    chunks = resp.streaming_content if getattr(resp, "streaming", False) else [resp.content]
    buf, raw = io.BytesIO(), 0
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=6) as gz:
        for i, chunk in enumerate(chunks):
            data = chunk if isinstance(chunk, bytes) else str(chunk).encode("utf-8")
            gz.write(data)
            raw += len(data)
            if i % 50 == 0:
                BackgroundJob.objects.filter(pk=job.pk).update(heartbeat=timezone.now())
                if buf.tell() > cap:
                    return _fail(job, "This export is too large to prepare in the background. Narrow the filters and try again.")
    compressed = buf.getvalue()
    if len(compressed) > cap:
        return _fail(job, "This export is too large to prepare in the background. Narrow the filters and try again.")
    expires = timezone.now() + datetime.timedelta(hours=int(config.get("OPS_DEFERRED_RETENTION_HOURS")))
    result = {"filename": f"{base}.{fmt}", "content_type": resp["Content-Type"], "bytes": raw,
              "gz_b64": base64.b64encode(compressed).decode("ascii"), "expires_at": expires.isoformat()}
    BackgroundJob.objects.filter(pk=job.pk).update(
        status=BackgroundJob.STATUS_DONE, result=result, finished_at=timezone.now(), processed=1, total=1, error="")
    services.log_audit(user, "export", f"{model_name.title()} export ({fmt}) prepared in the background",
                       {"query": p.get("query", "")[:300], "deferred": True, "job_id": job.pk}, model_name)


def public_result(job):
    """The job's result WITHOUT the stored file bytes (safe to send to the browser while polling)."""
    return {k: v for k, v in (job.result or {}).items() if k != "gz_b64"}


def read_file(job):
    """(bytes, filename, content_type) or None when the file is not ready, expired or purged."""
    r = job.result or {}
    if job.kind != KIND or job.status != BackgroundJob.STATUS_DONE or not r.get("gz_b64"):
        return None
    try:
        if datetime.datetime.fromisoformat(r["expires_at"]) <= timezone.now():
            return None
        return gzip.decompress(base64.b64decode(r["gz_b64"])), r["filename"], r["content_type"]
    except Exception:  # noqa: BLE001
        return None


@platform_level
def purge_expired():
    """Drops the stored bytes of expired exports (the job row stays as history). Returns how many were purged."""
    n = 0
    for job in BackgroundJob.objects.filter(kind=KIND, status=BackgroundJob.STATUS_DONE).exclude(result={}):
        r = job.result or {}
        try:
            expired = r.get("gz_b64") and datetime.datetime.fromisoformat(r["expires_at"]) <= timezone.now()
        except (KeyError, ValueError):
            expired = True
        if expired:
            BackgroundJob.objects.filter(pk=job.pk).update(result={"expired": True, "filename": r.get("filename", "")})
            n += 1
    return n


@platform_level
def recover_stuck(now=None):
    """Interrupted exports (running, no heartbeat for OPS_DEFERRED_STALL_SECONDS) go back to the queue, at most
    OPS_DEFERRED_MAX_ATTEMPTS times; after that they are marked failed. Returns (requeued, failed)."""
    now = now or timezone.now()
    cutoff = now - datetime.timedelta(seconds=int(config.get("OPS_DEFERRED_STALL_SECONDS")))
    requeued = failed = 0
    stuck = BackgroundJob.objects.filter(kind=KIND, status=BackgroundJob.STATUS_RUNNING).filter(heartbeat__lt=cutoff)
    for job in stuck:
        attempts = int((job.params or {}).get("_attempts", 0))
        if attempts < int(config.get("OPS_DEFERRED_MAX_ATTEMPTS")):
            params = {**(job.params or {}), "_attempts": attempts + 1}
            n = BackgroundJob.objects.filter(pk=job.pk, status=BackgroundJob.STATUS_RUNNING, heartbeat=job.heartbeat).update(
                status=BackgroundJob.STATUS_QUEUED, params=params, heartbeat=None, error="")   # compare-and-swap: one instance wins
            if n:
                requeued += 1
                with organization_context(job.organization_id):     # the audit row belongs to the job's organisation
                    services.log_audit(None, "export_requeued", f"Interrupted export re-queued (attempt {attempts + 2})",
                                       {"job_id": job.pk}, "export", job.pk)
        else:
            n = BackgroundJob.objects.filter(pk=job.pk, status=BackgroundJob.STATUS_RUNNING, heartbeat=job.heartbeat).update(
                status=BackgroundJob.STATUS_FAILED, finished_at=now,
                error="This export was interrupted several times and was stopped. Please request it again.")
            failed += bool(n)
    return requeued, failed


def start_if_allowed(job):
    """Thread mode: start a queued export when pressure allows (worker mode leaves it to `run_jobs`)."""
    if job.kind != KIND or job.status != BackgroundJob.STATUS_QUEUED:
        return False
    if getattr(settings, "CRM_JOBS_MODE", "thread") == "worker" or not can_run_now():
        return False
    if not BackgroundJob.objects.filter(pk=job.pk, status=BackgroundJob.STATUS_QUEUED).update(
            status=BackgroundJob.STATUS_RUNNING, heartbeat=timezone.now()):
        return False                                       # another instance/request already took it
    if getattr(settings, "CRM_JOBS_INLINE", False):
        services._run_job(job.pk, close=False)
    else:
        threading.Thread(target=services._run_job, args=(job.pk,), daemon=True).start()
    return True


def drain(limit=3):
    """Start up to `limit` queued exports, oldest first (thread mode). Returns how many were started."""
    started = 0
    for job in BackgroundJob.objects.filter(kind=KIND, status=BackgroundJob.STATUS_QUEUED).order_by("created_at")[:limit]:
        started += bool(start_if_allowed(job))
    return started
