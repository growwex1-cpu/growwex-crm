"""
Temporary-unavailable (503) and server-error (500) responses.

Design rules
* Works when the database is down: nothing here touches the ORM except the optional, exception-guarded "is the user
  signed in" check; the template is standalone (no context processors, no session, no DB).
* Never shows a traceback, SQL, settings or any internal detail. The real error is logged (with the request id) by
  Django / the caller; this module only decides what the visitor sees. It hides nothing from the logs.
* Content negotiation: browsers (Accept: text/html) get the Growwex page; fetch/AJAX/API callers get JSON; anything else
  keeps the previous short plain-text answer.
* "Try Again" is a plain GET link to the same URL for GET pages. After a failed POST it goes BACK to the form (the browser
  keeps what was typed) and nothing is ever re-submitted automatically.
* Only 503 (temporary) and 500 use this page; 400/403/404 keep their own pages.
"""
import logging
import uuid

from django.http import HttpResponse, HttpResponseServerError, JsonResponse
from django.template.loader import render_to_string

logger = logging.getLogger("crm.errors")

BUSY_HEADING = "We're experiencing a little delay"
BUSY_TEXT = "Our servers are temporarily busy. Your data is safe. Please try again in a moment."
ERROR_HEADING = "Something didn't go as planned"
ERROR_TEXT = ("We hit an unexpected problem and have logged it for our team. Your data is safe. "
              "Please try again in a moment.")
POST_NOTE = ("To avoid doing the same thing twice we will not resend your form automatically. Go back, check that your "
             "last change was saved, and submit again if it was not.")


def request_id_of(request):
    rid = getattr(request, "request_id", "") or ""
    return rid if rid else uuid.uuid4().hex[:12]


def _accept(request):
    return (request.META.get("HTTP_ACCEPT") or "").lower()


def wants_html(request):
    return "text/html" in _accept(request)


def wants_json(request):
    accept = _accept(request)
    return request.META.get("HTTP_X_REQUESTED_WITH") == "XMLHttpRequest" or ("application/json" in accept and "text/html" not in accept)


def _signed_in(request):
    try:                                      # may need the session/DB; if that is what is broken, simply say "no"
        user = getattr(request, "user", None)
        return bool(user is not None and user.is_authenticated)
    except Exception:  # noqa: BLE001
        return False


def _dashboard_url():
    try:
        from django.urls import reverse

        return reverse("dashboard")
    except Exception:  # noqa: BLE001
        return "/"


def render_page(request, status, heading, message):
    rid = request_id_of(request)
    is_get = request.method in ("GET", "HEAD")
    path = request.get_full_path() if is_get else ""
    context = {
        "title": heading, "heading": heading, "message": message, "request_id": rid, "status": status,
        "can_retry": bool(is_get and path.startswith("/")), "retry_url": path, "home_url": _dashboard_url(),
        "dashboard_url": _dashboard_url(), "authenticated": _signed_in(request),
        "post_note": "" if is_get else POST_NOTE,
    }
    response = HttpResponse(render_to_string("errors/service_unavailable.html", context), status=status, content_type="text/html; charset=utf-8")
    response["X-Request-ID"] = rid
    response["Cache-Control"] = "no-store"
    if status == 503:
        response["Retry-After"] = "30"
    return response


def busy_response(request, message="", retry_after=30, reason=""):
    """A temporary 503 (overload protection, export cap, database unreachable). Logged with the request id."""
    rid = request_id_of(request)
    logger.warning("temporary unavailable id=%s reason=%s method=%s", rid, reason or "overload", getattr(request, "method", "?"))
    try:
        if wants_html(request):
            return render_page(request, 503, BUSY_HEADING, BUSY_TEXT)
        if wants_json(request):
            response = JsonResponse({"error": "temporarily_unavailable", "message": BUSY_TEXT, "request_id": rid, "retry_after": retry_after}, status=503)
        else:
            response = HttpResponse(message or BUSY_TEXT, status=503, content_type="text/plain")
    except Exception:  # noqa: BLE001 - the error page itself must never fail
        response = HttpResponse(BUSY_TEXT, status=503, content_type="text/plain")
    response["Retry-After"] = str(retry_after)
    response["X-Request-ID"] = rid
    return response


def server_error(request, *args, **kwargs):
    """handler500. The traceback is already logged by Django (django.request); the visitor only gets a reference id."""
    rid = request_id_of(request)
    try:
        if wants_json(request):
            response = JsonResponse({"error": "server_error", "message": ERROR_TEXT, "request_id": rid}, status=500)
            response["X-Request-ID"] = rid
            return response
        if wants_html(request) or not _accept(request):
            return render_page(request, 500, ERROR_HEADING, ERROR_TEXT)
        response = HttpResponse(f"Server error. Reference: {rid}", status=500, content_type="text/plain")
        response["X-Request-ID"] = rid
        return response
    except Exception:  # noqa: BLE001 - last resort: a bare response, never an exception inside the error handler
        logger.exception("error page failed to render id=%s", rid)
        return HttpResponseServerError(f"Server error. Reference: {rid}", content_type="text/plain")
