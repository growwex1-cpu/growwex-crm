"""
Request correlation for incident investigation.

* Every request gets an id (the caller's X-Request-ID when it is well formed, else a fresh one), exposed as
  ``request.request_id``, as the ``X-Request-ID`` response header, on the error pages, and on EVERY log line written while
  the request runs (``rid=...``), so a "Server Busy" report, a slow-request warning, a database error and a lead-sync
  line can be matched by grepping one id in the Render logs.
* A database that cannot be reached / is out of connections (OperationalError / InterfaceError) becomes a proper
  temporary 503 page instead of an unexplained 500. The exception is still logged with its traceback.
* 5xx responses are logged once with the route, method and duration.
* After the response is built it lets a stalled lead-sync queue restart itself (crm.lead_sync.kick_if_stalled): a
  throttled, off-request safety net for deployments without a worker.
"""
import contextvars
import logging
import re
import time
import uuid

from django.db import InterfaceError, OperationalError

logger = logging.getLogger("crm.request")
request_id_var = contextvars.ContextVar("crm_request_id", default="-")
_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class RequestIdFilter(logging.Filter):
    """Adds ``record.request_id`` (the id of the request being served, or '-' outside a request)."""

    def filter(self, record):
        record.request_id = request_id_var.get()
        return True


class RequestContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming = request.META.get("HTTP_X_REQUEST_ID", "")
        rid = incoming if _ID_RE.match(incoming) else uuid.uuid4().hex[:16]
        request.request_id = rid
        token = request_id_var.set(rid)
        started = time.perf_counter()
        try:
            response = self.get_response(request)
            response["X-Request-ID"] = rid
            if response.status_code >= 500:
                match = getattr(request, "resolver_match", None)
                logger.warning("server response status=%s method=%s route=%s ms=%.0f", response.status_code, request.method,
                               (match.url_name if match is not None else None) or "unmatched", (time.perf_counter() - started) * 1000.0)
            return response
        finally:
            request_id_var.reset(token)
            self._kick_queue()

    def process_exception(self, request, exception):
        if isinstance(exception, (OperationalError, InterfaceError)):
            # Real cause stays visible in the logs; the visitor gets a temporary-unavailable page, not a blank 500.
            logger.error("database unavailable method=%s path=%s error=%s", request.method, request.path, type(exception).__name__,
                         exc_info=exception)
            from .error_views import busy_response

            return busy_response(request, reason="database")
        return None

    @staticmethod
    def _kick_queue():
        try:
            from . import lead_sync

            lead_sync.kick_if_stalled()
        except Exception:  # noqa: BLE001 - a safety net must never break a request
            logger.debug("lead sync kick failed", exc_info=True)
