"""
Optional AI adapter - ADVISORY ONLY.

* Off by default. Needs OPS_AI_ENABLED=1, OPS_AI_MODEL and the OPS_AI_API_KEY environment variable.
* Sends only aggregated numbers and route names (no customer data, no user names, no phone numbers, no URLs with
  parameters). The key is read from the environment at call time and never logged or stored.
* The reply is plain text, truncated and stored for humans to read. It is NEVER parsed into actions: what the engine
  may do is decided only by analyzer.py + actions.ALLOWED.
* Hard timeout, a daily call budget counted in the audit log (shared by all workers) and a full fallback: on any
  error the CRM simply shows the deterministic findings.
"""
import datetime
import json
import logging
import os

from django.utils import timezone

from . import config

logger = logging.getLogger("crm.ops")

DEFAULT_ENDPOINT = "https://api.anthropic.com/v1/messages"
MAX_REPLY_CHARS = 2000
SYSTEM_PROMPT = (
    "You are a site-reliability assistant for a small Django/PostgreSQL CRM running on a single small server. You are "
    "given aggregated health metrics and the findings of a rule engine. Reply with at most five short bullet points: "
    "the most likely causes and the safest next checks, most important first. You cannot run anything and nothing you "
    "write is executed automatically. Do not suggest deleting data, changing secrets, or running SQL you have not "
    "explained. If the evidence is thin, say so."
)


def configured():
    return bool(config.get("OPS_AI_ENABLED") and (os.environ.get("OPS_AI_MODEL") or "").strip()
                and (os.environ.get("OPS_AI_API_KEY") or "").strip())


def _calls_today():
    from ..models import AuditLog

    since = timezone.now() - datetime.timedelta(days=1)
    return AuditLog.objects.filter(action__in=("ops_ai_advice", "ops_ai_failed"), created_at__gte=since).count()


def build_payload(snapshot, findings):
    """The only data that ever leaves the server: numbers, route names and finding codes."""
    req = snapshot.get("requests", {})
    keep_req = {k: req.get(k) for k in ("window_seconds", "count", "error_rate", "p50_ms", "p95_ms", "max_ms",
                                         "avg_queries", "db_share")}
    keep_req["routes"] = [{k: r.get(k) for k in ("route", "count", "p95_ms", "avg_queries", "errors")}
                          for r in req.get("routes", [])[:8]]
    return {"requests": keep_req, "resources": snapshot.get("resources", {}), "db": snapshot.get("db", {}),
            "backlog": snapshot.get("backlog", {}),
            "findings": [{"code": f.code, "severity": f.severity, "title": f.title, "evidence": f.evidence} for f in findings]}


def advise(snapshot, findings):
    """Returns (text, meta). text is None when no advice was produced; meta['reason'] says why. Never raises."""
    if not configured():
        return None, {"reason": "AI advice is not enabled/configured"}
    try:
        if _calls_today() >= int(config.get("OPS_AI_MAX_CALLS_PER_DAY")):
            return None, {"reason": "daily AI call budget used up"}
    except Exception:  # noqa: BLE001
        return None, {"reason": "could not check the AI call budget"}
    model = os.environ["OPS_AI_MODEL"].strip()
    endpoint = (os.environ.get("OPS_AI_ENDPOINT") or DEFAULT_ENDPOINT).strip()
    body = {"model": model, "max_tokens": 500, "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": json.dumps(build_payload(snapshot, findings), default=str)[:8000]}]}
    try:
        import requests

        resp = requests.post(
            endpoint, json=body, timeout=float(config.get("OPS_AI_TIMEOUT_SECONDS")),
            headers={"x-api-key": os.environ["OPS_AI_API_KEY"].strip(), "anthropic-version": "2023-06-01",
                     "content-type": "application/json"})
        resp.raise_for_status()
        data = resp.json()
        text = "".join(part.get("text", "") for part in data.get("content", []) if isinstance(part, dict)
                       and part.get("type") == "text").strip()
        if not text:
            return None, {"reason": "the AI provider returned no text", "model": model, "failed": True}
        return text[:MAX_REPLY_CHARS], {"model": model, "provider": "anthropic"}
    except Exception as exc:  # noqa: BLE001 - timeouts, HTTP errors, bad JSON ...
        logger.warning("AI advice failed: %s", type(exc).__name__)   # exception TYPE only: never the key or the body
        return None, {"reason": f"AI request failed ({type(exc).__name__})", "model": model, "failed": True}
