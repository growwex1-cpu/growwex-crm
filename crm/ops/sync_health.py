"""
Lead-sync queue diagnosis. Pure functions (no Django, no database, no network) so every rule is unit-testable.

The old finding said one thing, "oldest due event waited N min, check the worker and n8n", whatever the cause. That sent
people to n8n when the real problem was that nothing was draining the queue. This module tells the causes apart, and it
never blames n8n just because an event is pending:

  workflow_disabled  an admin switched the Lead Sync workflow off (or it has no URL): events wait on purpose
  worker_stopped     events are due, but no drain pass has run recently      -> start / fix the worker
  n8n_unreachable    a drain IS running and the recent deliveries failed     -> check n8n / the webhook
  retrying           events failed before and are waiting for their next try -> usually self-healing
  delayed            events are due, a worker is alive, nothing is failing   -> slow queue / heavy load
  ok                 nothing to report

`classify(bl)` reads the "backlog" dictionary built by metrics.backlog().
"""

WORKER_STALE_SECONDS = 120          # a drain pass runs at least every 30 s; 2 min without one means it is not running
DELIVERY_FAILURE_WINDOW_SECONDS = 900


def _num(value, default=0):
    return default if value is None else value


def n8n_failing(last_success_age_s, last_failure_age_s, breaker_open, window=DELIVERY_FAILURE_WINDOW_SECONDS):
    """True when deliveries are currently failing: the circuit breaker is open, or the latest recorded outcome is a failure
    that happened recently (a failure older than the last success, or older than `window`, is history, not a current fault)."""
    if breaker_open:
        return True
    if last_failure_age_s is None or last_failure_age_s > window:
        return False
    return last_success_age_s is None or last_failure_age_s < last_success_age_s


def worker_is_stale(worker_age_s, stale_after=WORKER_STALE_SECONDS):
    """worker_age_s None = unknown (no figure supplied): never accuse the worker on missing data."""
    return worker_age_s is not None and worker_age_s >= stale_after


def classify(bl, warn_age_s=600, stale_after=WORKER_STALE_SECONDS):
    """
    One of 'ok', 'workflow_disabled', 'worker_stopped', 'n8n_unreachable', 'retrying', 'delayed'.
    Age-based kinds only apply once the oldest DUE event has waited `warn_age_s`; a young queue is simply busy.
    """
    pending = _num(bl.get("sync_pending"))
    if bl.get("sync_enabled") is False and pending:
        return "workflow_disabled"
    age = bl.get("sync_oldest_age_s")
    if age is None or age < warn_age_s:
        return "ok"
    if worker_is_stale(bl.get("sync_worker_age_s"), stale_after):
        return "worker_stopped"
    if bl.get("sync_n8n_failing"):
        return "n8n_unreachable"
    if _num(bl.get("sync_retrying")) > 0:
        return "retrying"
    return "delayed"


# What the dashboard says about each kind: (finding code, title template, recommendation)
MESSAGES = {
    "workflow_disabled": (
        "sync_workflow_disabled", "{pending} lead sync event(s) are waiting because the Lead Sync workflow is off or has no URL",
        "Leads are safe. Open Settings \u2192 Integrations \u2192 n8n Automation, enable Lead Sync and check its URL; the queue then drains by itself."),
    "worker_stopped": (
        "sync_worker_stopped", "The lead-sync worker is not running: the oldest due event has waited {minutes:.0f} min",
        "Leads are safe (durable queue). Start `python manage.py process_lead_sync --loop` as a Render Background Worker "
        "(docs/QUEUE_AND_BUSY_FIX.md). n8n is not implicated: nothing has tried to send."),
    "n8n_unreachable": (
        "sync_n8n_unreachable", "n8n is not accepting lead syncs: recent deliveries failed ({minutes:.0f} min oldest due)",
        "Leads are safe and will retry with back-off. Open Settings \u2192 Integrations, press Test Connection on Lead Sync, "
        "and check the n8n workflow is Active (production URL)."),
    "retrying": (
        "sync_retrying", "{retrying} lead sync event(s) are retrying after an earlier failure ({minutes:.0f} min oldest due)",
        "Leads are safe. Retries run automatically with exponential back-off; no action is needed unless this persists."),
    "delayed": (
        "sync_delayed", "The oldest due lead-sync event has waited {minutes:.0f} min",
        "Leads are safe (durable queue). A worker is running and nothing is failing, so the queue is just slow: look for a "
        "large bulk operation or heavy server load."),
}


def describe(kind, bl):
    """(code, title, recommendation) for a kind from classify(); None for 'ok'."""
    if kind == "ok":
        return None
    code, title, rec = MESSAGES[kind]
    return code, title.format(pending=_num(bl.get("sync_pending")), retrying=_num(bl.get("sync_retrying")),
                              minutes=_num(bl.get("sync_oldest_age_s")) / 60.0), rec
