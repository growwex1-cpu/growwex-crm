"""Reports and Performance Analytics pages, their JSON feed and the report exports."""
import logging

from django.db.models import Min

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import analytics, bi, filters, report_export, services
from .decorators import permission_required
from .models import Lead
from .ops.limits import limit_concurrency

logger = logging.getLogger("crm")
FORMATS = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
           "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}
VIEWS = ("overview", "staff", "trends")


def _context(request):
    f, errors = bi.parse_filters(request.GET)
    caps = bi.capabilities_for(request.user)
    report = bi.build_report(f, caps)
    for e in errors:
        messages.warning(request, e)
    return f, caps, report


def _presets(f):
    import datetime
    from django.utils import timezone
    today = timezone.localdate()
    base = {"staff": f.staff or "", "status": f.status, "source": f.source}
    spans = [("7D", 6), ("30D", 29), ("90D", 89), ("12M", 364)]
    out = [(label, {**base, "from": (today - datetime.timedelta(days=n)).isoformat(), "to": today.isoformat()}) for label, n in spans]
    out.append(("This month", {**base, "from": today.replace(day=1).isoformat(), "to": today.isoformat()}))
    first = Lead.objects.order_by().aggregate(m=Min("created_at"))["m"]
    if first:   # the original "whole history" report is one click away
        out.append(("All time", {**base, "from": max(timezone.localtime(first).date(), today - datetime.timedelta(days=bi.MAX_RANGE_DAYS - 1)).isoformat(), "to": today.isoformat()}))
    from urllib.parse import urlencode
    return [(label, urlencode({k: v for k, v in q.items() if v not in ("", None)})) for label, q in out]


def _filter_context(f, caps):
    return {
        "presets": _presets(f),
        "f": f, "staff_members": services.active_staff().filter(staff_profile__role="staff"),
        "status_choices": Lead.STATUS_CHOICES, "sources": bi.source_options(),
        "filter_qs": "&".join(f"{k}={v}" for k, v in f.as_params().items() if k != "grain" and v not in ("", None)),
        "export_sections": [(k, v[0]) for k, v in report_export.SECTIONS.items() if v[1] is None or caps.get(v[1])],
        "export_params": {k: v for k, v in f.as_params().items()},
    }


@permission_required("analytics_view")
def reports(request):
    f, caps, report = _context(request)
    ctx = {"report": report, "active_page": "reports", "data_url": reverse("bi_data"), **_filter_context(f, caps)}
    ctx["export_url"] = reverse("reports_export")
    return render(request, "reports.html", ctx)


@permission_required("analytics_view")
def performance(request):
    f, caps, report = _context(request)
    view = request.GET.get("view") if request.GET.get("view") in VIEWS else "overview"
    ctx = {"report": report, "active_page": "analytics", "view": view, "data_url": reverse("bi_data"), "GET": request.GET,
           **_filter_context(f, caps)}
    if view == "staff":
        # 10 staff per page in each table (charts above keep using the full report data: they are not listings)
        ctx["staff_page"], ctx["staff_qs"] = filters.pager(request, list(report["staff"]), "page")
        # the original combined (leads + contacts) table stays available, unchanged
        legacy = analytics.staff_performance({"from": f.start.isoformat(), "to": f.end.isoformat()},
                                             user_ids=[f.staff] if f.staff else None)
        ctx["legacy_page"], ctx["legacy_qs"] = filters.pager(request, list(legacy), "lpage")
        ctx["legacy_rows"] = ctx["legacy_page"].object_list
        if f.staff:
            ctx["one"] = next((r for r in report["staff"] if r["id"] == f.staff), None)
    return render(request, "analytics/performance.html", ctx)


@never_cache
@require_GET
@permission_required("analytics_view")
def bi_data(request):
    """JSON feed for the pages' near-real-time refresh. Same validated filters, same permissions, same cache."""
    f, errors = bi.parse_filters(request.GET)
    resp = JsonResponse(bi.build_report(f, bi.capabilities_for(request.user)))
    resp["Cache-Control"] = "private, no-store"
    return resp


@never_cache
@require_GET
@permission_required("analytics_view")
@limit_concurrency("export")
def reports_export(request):
    fmt = (request.GET.get("fmt") or "").lower()
    if fmt not in ("pdf", "docx", "xlsx", "csv"):
        messages.error(request, "Choose a download format.")
        return redirect("reports")
    f, errors = bi.parse_filters(request.GET)
    if errors:   # never silently export a different period than the one asked for
        for e in errors:
            messages.error(request, e)
        return redirect("reports")
    caps = bi.capabilities_for(request.user)
    try:
        sections = report_export.resolve_sections(request.GET.get("sections"), caps)
    except report_export.ExportError as exc:
        messages.error(request, str(exc))
        return redirect("reports")
    except PermissionError:
        raise PermissionDenied("You don't have permission to export that report.")

    report = bi.build_report(f, caps)
    tbls = report_export.tables(report, sections, request.user, f)
    try:
        if fmt == "csv":
            body, name, ctype = report_export.build_csv(tbls, report)
        else:
            body = {"pdf": lambda: report_export.build_pdf(tbls, report, sections),
                    "docx": lambda: report_export.build_docx(tbls, report, sections),
                    "xlsx": lambda: report_export.build_xlsx(tbls, report)}[fmt]()
            name, ctype = report_export.filename("report", fmt, report), FORMATS[fmt]
    except Exception:  # noqa: BLE001 - a broken export must be a clear message, not a stack trace
        logger.exception("Report export failed (%s)", fmt)
        messages.error(request, "The report could not be generated. Please try again or choose another format.")
        return redirect("reports")
    services.log_audit(request.user, "report_export", f"Report export ({fmt}): {', '.join(sections)}",
                       {"format": fmt, "sections": sections, "from": f.start.isoformat(), "to": f.end.isoformat(),
                        "staff": f.staff, "status": f.status, "source": f.source}, "report")
    resp = HttpResponse(body, content_type=ctype)
    resp["Content-Disposition"] = f'attachment; filename="{name}"'
    resp["Cache-Control"] = "private, no-store"
    resp["X-Content-Type-Options"] = "nosniff"
    return resp
