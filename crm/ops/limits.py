"""
Concurrency guard for memory-heavy views (audit KM-027). A non-blocking semaphore per name: when the limit is
reached the request gets a clear 503 + Retry-After instead of piling on more memory. 0 disables the guard.

Scope: per worker process. It covers the time the view takes to build its response (the XLSX export builds the whole
workbook in memory there); a streamed CSV body is sent after the view returns and is not counted.
"""
import threading
from functools import wraps

from django.http import HttpResponse

from . import config

_lock = threading.Lock()
_state = {}   # name -> (limit, BoundedSemaphore)


def _semaphore(name, limit):
    with _lock:
        current = _state.get(name)
        if current is None or current[0] != limit:
            _state[name] = (limit, threading.BoundedSemaphore(limit))
        return _state[name][1]


def reset():
    with _lock:
        _state.clear()


def limit_concurrency(name, setting="OPS_MAX_CONCURRENT_EXPORTS"):
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            limit = int(config.get(setting) or 0)
            if limit <= 0:
                return view(request, *args, **kwargs)
            sem = _semaphore(name, limit)
            if not sem.acquire(blocking=False):
                from ..error_views import busy_response

                return busy_response(request, "The server is busy preparing other downloads. Please try again in a minute.",
                                     retry_after=30, reason="export_concurrency")
            try:
                return view(request, *args, **kwargs)
            finally:
                sem.release()
        return wrapped
    return decorator
