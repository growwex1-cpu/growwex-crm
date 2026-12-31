"""Quick-add drawer support. The drawer shows the SAME lead/contact create pages (same forms, validation, permissions,
history and integrations) without the CRM chrome: ``?embed=1``. This only changes framing and what a success looks like."""
from functools import wraps
from urllib.parse import urlsplit

from django.shortcuts import render
from django.urls import Resolver404, resolve

CREATED = {"lead_detail": "lead", "contact_detail": "contact"}


def embeddable(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        response = view(request, *args, **kwargs)
        if request.GET.get("embed") != "1":
            return response
        if response.status_code == 302:
            try:
                kind = CREATED.get(resolve(urlsplit(response["Location"]).path).url_name)
            except Resolver404:
                kind = None
            if kind:            # saved (or this exact submit was already saved): confirm inside the drawer
                response = render(request, "quick_add/done.html", {"record_url": response["Location"], "kind": kind})
        response["X-Frame-Options"] = "SAMEORIGIN"       # only our own pages may frame these two forms
        return response
    return wrapped
