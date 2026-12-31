"""
'Load more' support for the paginated lists (leads, contacts): the browser asks for ONLY the <tr> rows of the next page.

Rules that keep it safe:
  * it is an enhancement of the normal paginated URL: same permission decorator, same filters, same sort, same page size;
    a plain browser navigation (no `X-Requested-With: fetch`) never receives a fragment;
  * an out-of-range page returns NO rows (filters.paginate() would otherwise fall back to page 1 and repeat records);
  * the response says where the next page is (`X-Next-Page-URL`, empty on the last page) and how many rows match
    (`X-Total-Count`); it is never cached (`private, no-store`).
"""
from django.http import HttpResponse
from django.shortcuts import render

from . import filters


def wants_rows(request):
    return request.GET.get("rows") == "1" and request.headers.get("X-Requested-With") == "fetch"


def rows_response(request, page, template, ctx):
    try:
        requested = int(request.GET.get("page") or 1)
    except ValueError:
        requested = 1
    in_range = requested == page.number
    resp = render(request, template, ctx) if in_range else HttpResponse("")
    resp["X-Total-Count"] = str(page.paginator.count)
    qs = filters.querystring_without(request, "page", "rows")
    resp["X-Next-Page-URL"] = (f"?{qs}{'&' if qs else ''}page={page.next_page_number()}&rows=1"
                               if in_range and page.has_next() else "")
    resp["Cache-Control"] = "private, no-store"
    return resp
