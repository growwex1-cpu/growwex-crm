"""
Per-request timing, query counting, SQL-shape sampling, a correlation id (X-Request-ID) and admission control.

Overhead budget (documented in docs/OPS_LOAD_MANAGEMENT.md): two perf_counter() calls, one execute_wrapper and one
lock-protected deque append per request; SQL shapes are fingerprinted for only OPS_QUERY_SAMPLE_RATE (default 10%) of
requests, at ~10 microseconds per query (measured, pure Python). Query text is normalised (no parameters) and
never stored raw; only counts, elapsed time and shapes are kept. While the audited "defer_heavy_requests" mitigation
is active, HEAVY read-only requests may get a 503 (see workload.py); nothing else is ever deferred.
"""
import logging
import random
import re
import time
import uuid

from django.db import connection

from . import actions, config, metrics, policy, service, workload
from .fingerprint import fingerprint

logger = logging.getLogger("crm.ops")
_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class _QueryCounter:
    __slots__ = ("n", "seconds", "sample", "shapes")

    def __init__(self, sample=False):
        self.n, self.seconds, self.sample, self.shapes = 0, 0.0, sample, None

    def __call__(self, execute, sql, params, many, context):
        start = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            elapsed = time.perf_counter() - start
            self.n += 1
            self.seconds += elapsed
            if self.sample:
                try:
                    fid, text = fingerprint(sql)
                    if self.shapes is None:
                        self.shapes = {}
                    entry = self.shapes.get(fid)
                    if entry is None:
                        self.shapes[fid] = [text, 1, elapsed * 1000.0]
                    else:
                        entry[1] += 1
                        entry[2] += elapsed * 1000.0
                except Exception:  # noqa: BLE001 - observability must never break a query
                    pass


class OpsMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not config.get("OPS_ENABLED"):
            return self.get_response(request)
        incoming = request.META.get("HTTP_X_REQUEST_ID", "")
        if not getattr(request, "request_id", ""):          # RequestContextMiddleware normally set it already
            request.request_id = incoming if _ID_RE.match(incoming) else uuid.uuid4().hex[:16]

        deferred = workload.check(request, actions, policy) if config.get("OPS_ADMISSION_CONTROL") else None   # HEAVY GET/HEAD only
        if deferred is not None:
            deferred["X-Request-ID"] = request.request_id
            return deferred                                        # not counted as a server error (no feedback loop)

        counter = _QueryCounter(sample=random.random() < float(config.get("OPS_QUERY_SAMPLE_RATE")))
        status, start = 500, time.perf_counter()
        try:
            with connection.execute_wrapper(counter):
                response = self.get_response(request)
            status = response.status_code
            response["X-Request-ID"] = request.request_id
            return response
        finally:
            try:
                self._record(request, status, (time.perf_counter() - start) * 1000.0, counter)
            except Exception:  # noqa: BLE001 - observability must never break a request
                logger.debug("ops metrics recording failed", exc_info=True)

    @staticmethod
    def _record(request, status, ms, counter):
        match = getattr(request, "resolver_match", None)
        route = (match.url_name if match is not None else None) or "unmatched"   # never the raw path: bounded cardinality
        metrics.collector.record(route, request.method, status, ms, counter.n, counter.seconds * 1000.0)
        if counter.shapes:
            repeats = int(config.get("OPS_NPLUS1_REPEATS"))
            for fid, (text, count, total_ms) in counter.shapes.items():
                metrics.query_stats.observe(fid, text, count, total_ms, route)
                if count >= repeats:
                    metrics.query_stats.record_nplus1(route, fid, text, count)
        if ms >= config.get("OPS_SLOW_REQUEST_MS"):
            logger.warning("slow request id=%s route=%s method=%s status=%s ms=%.0f queries=%d db_ms=%.0f",
                           request.request_id, route, request.method, status, ms, counter.n, counter.seconds * 1000.0)
        service.maybe_run_in_background()
