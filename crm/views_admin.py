"""Admin-only screens: Settings, Document Checklist manager, Audit Log, Analytics, Staff detail."""
import datetime

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count, Max
from django.shortcuts import get_object_or_404, redirect, render
from tenancy.access import org_users

from . import access, analytics, attendance, attendance_verify, cache_utils, filters, services
from .decorators import active_account_required, admin_required, permission_required
from .forms import DocumentTypeForm
from .models import AttendanceEvent, AuditLog, Contact, DocumentHistory, DocumentType, Holiday, ImportBatch, Lead, LeadDocument, Setting, user_label
from .settings_store import (
    BOOL_KEYS, DEFAULTS, get_bool, get_int, get_setting, set_setting,
)

# Order = order of the Settings sidebar. "holidays" is a pointer to the existing Holidays screen (no duplicated
# CRUD); "documents" is likewise a pointer to the Document Checklist manager.
SETTINGS_SECTIONS = [
    ("account", "Account"), ("leads", "Leads & Assignment"), ("imports", "Import"), ("integrations", "Integrations"),
    ("documents", "Document Checklist"), ("requirements", "Requirements & Form Fields"), ("attendance", "Attendance"), ("holidays", "Holidays"),
    ("security", "Security"), ("data", "Data Management"),
]


@active_account_required
def settings_page(request):
    admin = access.has_perm(request.user, "settings_manage")  # every section but "Account" needs Change settings
    section = request.GET.get("section") or request.POST.get("section") or "account"
    if section == "n8n":
        section = "integrations"   # the old single-URL section now lives under Integrations
    if not admin or section not in dict(SETTINGS_SECTIONS):
        section = "account"
    if request.method == "POST" and admin:
        handler = {"leads": _save_leads, "imports": _save_imports, "security": _save_security,
                   "attendance": _save_attendance_section}.get(section)
        if handler:
            handler(request)
        return redirect(f"{request.path}?section={section}")
    ctx = {
        "sections": SETTINGS_SECTIONS if admin else [("account", "Account")], "section": section,
        "active_page": "settings_page", "is_admin_view": admin,
        "s": {k: (get_bool(k) if k in BOOL_KEYS else get_setting(k)) for k in DEFAULTS},
    }
    if section == "integrations" and admin:
        from .views_integrations import build_cards

        ctx["webhook_cards"] = build_cards()
    if section == "attendance" and admin:
        cfg = attendance_verify.load_config()
        ctx.update({"att_problems": cfg.problems(), "att_detected_ip": attendance_verify.client_ip(request) or "unknown",
                    "att_open_events": AttendanceEvent.objects.filter(review_status="open").count()})
    if section == "attendance" and admin:
        wh = attendance.working_hours()
        ctx.update({"wh": wh, "wh_start_val": wh.start.strftime("%H:%M"), "wh_end_val": wh.end.strftime("%H:%M"),
                    "wh_days": [(i, name, (i in wh.working_days) if wh.working_days is not None
                                 else not attendance.is_weekly_off_legacy(i)) for i, name in WEEKDAYS],
                    "wh_full": wh.full_day_min_minutes, "wh_half": wh.half_day_min_minutes,
                    "wh_tz": settings.ATTENDANCE_TIMEZONE})
    if section == "holidays" and admin:
        today = attendance.business_date()
        active = Holiday.objects.active()
        ctx.update({"hol_upcoming": active.filter(start_date__gt=today).count(),
                    "hol_current": active.covering(today).count()})
    if section == "data" and admin:
        ctx.update({"n_leads": Lead.objects.count(), "n_contacts": Contact.objects.filter(is_deleted=False).count(),
                    "n_batches": ImportBatch.objects.count(), "n_audit": AuditLog.objects.count()})
    return render(request, "settings.html", ctx)


def _changed(request, before, after, label):
    diff = {k: {"from": before.get(k), "to": after[k]} for k in after if str(before.get(k)) != str(after[k])}
    if diff:
        services.log_audit(request.user, "settings_changed", f"{label} settings changed", {"changes": diff}, "settings")
    return diff


def _save_leads(request):
    keys = ["referrer_keeps_access", "staff_can_transfer", "staff_can_export"]
    before = {k: get_bool(k) for k in keys}
    after = {k: request.POST.get(k) == "on" for k in keys}
    for k, v in after.items():
        set_setting(k, v, request.user)
    _changed(request, before, after, "Lead & assignment")
    messages.success(request, "Lead settings saved.")


def _save_imports(request):
    try:
        chunk = int(request.POST.get("import_chunk_size", ""))
        mb = int(request.POST.get("import_max_file_mb", ""))
    except ValueError:
        messages.error(request, "Enter whole numbers.")
        return
    policy = request.POST.get("import_default_duplicate_policy")
    if not (200 <= chunk <= 10000) or not (1 <= mb <= 500) or policy not in dict(ImportBatch.DUP_CHOICES):
        messages.error(request, "Chunk size must be 200–10,000, max file size 1–500 MB, and a valid duplicate policy.")
        return
    before = {k: get_setting(k) for k in ("import_chunk_size", "import_max_file_mb", "import_default_duplicate_policy")}
    after = {"import_chunk_size": chunk, "import_max_file_mb": mb, "import_default_duplicate_policy": policy}
    for k, v in after.items():
        set_setting(k, v, request.user)
    _changed(request, before, after, "Import")
    messages.success(request, "Import settings saved.")


ATT_KEYS = (
    "att_office_lat", "att_office_lng", "att_geofence_radius_m", "att_max_accuracy_m", "att_office_ips",
    "att_require_geofence", "att_require_office_ip", "att_require_trusted_device", "att_repeat_threshold",
)


def _save_attendance(request):
    """Validates everything server-side; nothing is saved unless the whole form is valid."""
    post = request.POST
    lat_raw, lng_raw = post.get("att_office_lat", "").strip(), post.get("att_office_lng", "").strip()
    lat = attendance_verify._to_float(lat_raw, -90, 90) if lat_raw else None
    lng = attendance_verify._to_float(lng_raw, -180, 180) if lng_raw else None
    ips_text = post.get("att_office_ips", "").strip()
    nets, bad = attendance_verify.parse_allowlist(ips_text)
    req_geo = post.get("att_require_geofence") == "on"
    req_ip = post.get("att_require_office_ip") == "on"
    req_dev = post.get("att_require_trusted_device") == "on"
    errors = []
    if bool(lat_raw) != bool(lng_raw) or (lat_raw and (lat is None or lng is None)):
        errors.append("Enter a valid office latitude (-90 to 90) and longitude (-180 to 180), or leave both blank.")
    if req_geo and (lat is None or lng is None):
        errors.append("Set the office latitude and longitude before requiring the geofence.")
    try:
        radius = int(post.get("att_geofence_radius_m", ""))
        accuracy = int(post.get("att_max_accuracy_m", ""))
        repeat = int(post.get("att_repeat_threshold", ""))
    except ValueError:
        radius = accuracy = repeat = None
        errors.append("Radius, accuracy threshold and repeat threshold must be whole numbers.")
    if radius is not None and not (30 <= radius <= 2000):
        errors.append("Geofence radius must be between 30 and 2000 metres.")
    if accuracy is not None and not (10 <= accuracy <= 1000):
        errors.append("GPS accuracy threshold must be between 10 and 1000 metres.")
    if repeat is not None and not (2 <= repeat <= 50):
        errors.append("Repeated-attempt threshold must be between 2 and 50.")
    if bad:
        errors.append("These IP allow-list entries are invalid or too broad: " + ", ".join(bad[:5]) + ".")
    if req_ip and not nets:
        errors.append("Add at least one office IP or CIDR before requiring the office IP.")
    if errors:
        for e in errors:
            messages.error(request, e)
        return
    after = {
        "att_office_lat": "" if lat is None else f"{lat:.6f}", "att_office_lng": "" if lng is None else f"{lng:.6f}",
        "att_geofence_radius_m": radius, "att_max_accuracy_m": accuracy,
        "att_office_ips": "\n".join(str(n) for n in nets), "att_repeat_threshold": repeat,
        "att_require_geofence": req_geo, "att_require_office_ip": req_ip, "att_require_trusted_device": req_dev,
    }
    before = {k: (get_bool(k) if k in BOOL_KEYS else get_setting(k)) for k in ATT_KEYS}
    for k, v in after.items():
        set_setting(k, v, request.user)
    _changed(request, before, after, "Attendance verification")
    messages.success(request, "Attendance verification settings saved.")


def _save_attendance_section(request):
    """The Attendance settings page holds two independent forms; `form=working_hours` selects the second one."""
    (_save_working_hours if request.POST.get("form") == "working_hours" else _save_attendance)(request)


WEEKDAYS = [(0, "Mon"), (1, "Tue"), (2, "Wed"), (3, "Thu"), (4, "Fri"), (5, "Sat"), (6, "Sun")]
WH_KEYS = ("wh_start", "wh_end", "wh_lunch_minutes", "wh_working_days", "wh_auto_lunch_end", "wh_auto_end_day",
           "wh_deduct_lunch", "wh_full_day_min_minutes", "wh_half_day_min_minutes")


def _save_working_hours(request):
    """Settings -> Working Hours. Validated as a whole on the server; nothing is saved unless every field is valid."""
    post = request.POST
    errors = []

    def hhmm(name, label):
        raw = post.get(name, "").strip()
        try:
            hh, mm = raw.split(":")[:2]
            t = datetime.time(int(hh), int(mm))
            return t
        except (ValueError, TypeError):
            errors.append(f"{label} must be a time like 10:00.")
            return None

    start, end = hhmm("wh_start", "Working start time"), hhmm("wh_end", "Working end time")
    if start and end and end <= start:
        errors.append("Working end time must be later than the start time.")
    try:
        lunch = int(post.get("wh_lunch_minutes", "").strip())
        if not 5 <= lunch <= 240:
            errors.append("Lunch duration must be between 5 and 240 minutes.")
    except ValueError:
        lunch = None
        errors.append("Lunch duration must be a whole number of minutes.")
    if start and end and lunch and (datetime.datetime.combine(datetime.date.today(), end)
                                    - datetime.datetime.combine(datetime.date.today(), start)).total_seconds() / 60 <= lunch:
        errors.append("Lunch duration must be shorter than the working day.")
    days = sorted({int(d) for d in post.getlist("wh_day") if d.isdigit() and 0 <= int(d) <= 6})
    if not days:
        errors.append("Choose at least one working day.")
    full_raw, half_raw = post.get("wh_full_day_min_minutes", "").strip(), post.get("wh_half_day_min_minutes", "").strip()
    wh_now = attendance.working_hours()
    try:
        full = int(full_raw) if full_raw else wh_now.full_day_min_minutes
        half = int(half_raw) if half_raw else wh_now.half_day_min_minutes
        if not (1 <= half < full <= 1440):
            errors.append("Half-day minutes must be at least 1 and lower than the Full-day minutes (maximum 1440).")
    except ValueError:
        full = half = None
        errors.append("Full-day and Half-day minutes must be whole numbers.")
    if errors:
        for e in errors:
            messages.error(request, e)
        return
    after = {
        "wh_start": start.strftime("%H:%M"), "wh_end": end.strftime("%H:%M"), "wh_lunch_minutes": lunch,
        "wh_working_days": ",".join(str(d) for d in days),
        "wh_auto_lunch_end": post.get("wh_auto_lunch_end") == "on", "wh_auto_end_day": post.get("wh_auto_end_day") == "on",
        "wh_deduct_lunch": post.get("wh_deduct_lunch") == "on",
        "wh_full_day_min_minutes": full, "wh_half_day_min_minutes": half,
    }
    before = {k: (get_bool(k) if k in BOOL_KEYS else get_setting(k)) for k in WH_KEYS}
    for k, v in after.items():
        set_setting(k, v, request.user)
    _changed(request, before, after, "Working hours")
    messages.success(request, "Working hours saved. They apply from the next request; running lunches keep the "
                              "length they started with.")


def _save_security(request):
    before = {"allow_public_registration": get_bool("allow_public_registration")}
    after = {"allow_public_registration": request.POST.get("allow_public_registration") == "on"}
    set_setting("allow_public_registration", after["allow_public_registration"], request.user)
    _changed(request, before, after, "Security")
    messages.success(request, "Security settings saved.")


# ------------------------------------------------------------------ document checklist manager
def _renumber():
    for i, dt in enumerate(DocumentType.objects.filter(is_archived=False).order_by("sort_order", "id"), start=1):
        if dt.sort_order != i * 10:
            DocumentType.objects.filter(pk=dt.pk).update(sort_order=i * 10)


@permission_required("settings_manage")
def document_settings(request):
    """Add / rename / enable-disable / reorder / require / archive checklist documents."""
    edit_id = request.GET.get("edit")
    instance = DocumentType.objects.filter(pk=edit_id, is_archived=False).first() if edit_id else None

    if request.method == "POST":
        op = request.POST.get("op")
        dt = DocumentType.objects.filter(pk=request.POST.get("id") or 0, is_archived=False).first()
        if op == "save":
            form = DocumentTypeForm(request.POST, instance=dt)
            if form.is_valid():
                was_new = dt is None
                old_name = dt.name if dt else ""
                obj = form.save(commit=False)
                if was_new:
                    obj.sort_order = (DocumentType.objects.aggregate(m=Max("sort_order"))["m"] or 0) + 10
                obj.save()
                services.log_audit(request.user, "document_type_added" if was_new else "document_type_edited",
                                   f"Document '{obj.name}' " + ("added" if was_new else f"updated (was '{old_name}')"),
                                   {"required": obj.is_required, "default": obj.is_default, "active": obj.is_active},
                                   "document_type", obj.pk)
                messages.success(request, "Document saved.")
                return redirect("document_settings")
            return render(request, "settings_documents.html", _doc_ctx(request, form, instance=dt))
        if dt:
            if op == "toggle":
                dt.is_active = not dt.is_active
                dt.save(update_fields=["is_active"])
                services.log_audit(request.user, "document_type_disabled",
                                   f"Document '{dt.name}' {'enabled' if dt.is_active else 'disabled'}", {}, "document_type", dt.pk)
            elif op in ("up", "down"):
                with transaction.atomic():
                    _renumber()
                    dt.refresh_from_db()
                    ordered = list(DocumentType.objects.filter(is_archived=False).order_by("sort_order", "id"))
                    i = next(n for n, d in enumerate(ordered) if d.pk == dt.pk)
                    j = i - 1 if op == "up" else i + 1
                    if 0 <= j < len(ordered):
                        a, b = ordered[i], ordered[j]
                        DocumentType.objects.filter(pk=a.pk).update(sort_order=b.sort_order)
                        DocumentType.objects.filter(pk=b.pk).update(sort_order=a.sort_order)
            elif op == "delete":
                used = LeadDocument.objects.filter(document_type=dt).exists() or dt.lead_documents.exists()
                used = used or DocumentHistory.objects.filter(document_type=dt).exists()
                name = dt.name
                if used:  # never destroy history: archive instead (hidden everywhere, history intact)
                    dt.is_archived, dt.is_active = True, False
                    dt.save(update_fields=["is_archived", "is_active"])
                    msg = f"'{name}' has history, so it was archived instead of erased."
                else:
                    dt.delete()
                    msg = f"'{name}' was deleted."
                services.log_audit(request.user, "document_type_deleted", f"Document '{name}' removed", {"archived": used}, "document_type", "")
                messages.success(request, msg)
        return redirect("document_settings")
    return render(request, "settings_documents.html", _doc_ctx(request, DocumentTypeForm(instance=instance), instance=instance))


def _doc_ctx(request, form, instance=None):
    page, qs = filters.pager(request, DocumentType.objects.filter(is_archived=False).order_by("sort_order", "id"))
    docs = list(page.object_list)
    counts = dict(LeadDocument.objects.filter(received=True).values_list("document_type").annotate(n=Count("id")).values_list("document_type", "n"))
    for d in docs:
        d.received_count = counts.get(d.pk, 0)
    return {"docs": docs, "page": page, "querystring": qs, "form": form, "editing": instance, "active_page": "settings_page",
            "sections": SETTINGS_SECTIONS, "section": "documents", "is_admin_view": True}


# ------------------------------------------------------------------ audit log
@permission_required("audit_view")
def audit_log(request):
    qs = AuditLog.objects.all()
    p = request.GET
    if p.get("action"):
        qs = qs.filter(action=p["action"])
    if p.get("actor", "").isdigit():
        qs = qs.filter(actor_id=int(p["actor"]))
    if p.get("q"):
        qs = qs.filter(summary__icontains=p["q"].strip())
    qs = filters._range(qs, "created_at", p.get("from"), p.get("to"))
    page = filters.paginate(request, qs)
    return render(request, "audit_log.html", {
        "page": page, "logs": page.object_list, "querystring": filters.querystring_without(request, "page"),
        "actions": AuditLog.objects.order_by().values_list("action", flat=True).distinct(),
        "admins": org_users().filter(staff_profile__role="admin"), "GET": p, "active_page": "audit",
    })


# ------------------------------------------------------------------ analytics
@permission_required("analytics_view")
def performance(request):
    # Heavy whole-table aggregation, admin-only: cached 60 s per distinct date range (key = the only two
    # parameters analytics reads). Bumped on any lead/contact/assignment change in this process.
    rows = cache_utils.cached(
        "analytics_perf", (request.GET.get("from", ""), request.GET.get("to", "")), 60,
        lambda: analytics.staff_performance(request.GET))
    return render(request, "analytics/performance.html", {"rows": rows, "GET": request.GET, "active_page": "analytics"})


@permission_required("analytics_view")
def document_analytics(request):
    key = tuple(request.GET.get(k, "") for k in ("from", "to", "staff", "doc_status", "document"))
    report = cache_utils.cached("analytics_docs", key, 60, lambda: analytics.document_report(request.GET))
    doc_page, doc_qs = filters.pager(request, list(report["doc_rows"]), "dpage")
    staff_page, staff_qs = filters.pager(request, list(report["staff_rows"]), "page")
    report = {**report, "doc_rows": doc_page.object_list, "staff_rows": staff_page.object_list}
    return render(request, "analytics/documents.html", {
        "r": report, "GET": request.GET, "doc_page": doc_page, "doc_qs": doc_qs, "staff_page": staff_page, "staff_qs": staff_qs, "staff_members": services.active_staff(),
        "doc_types": services.active_doc_types(), "active_page": "analytics",
    })


# ------------------------------------------------------------------ staff detail
@permission_required("staff_view")
def staff_detail(request, user_id):
    target = get_object_or_404(org_users().select_related("staff_profile"), pk=user_id)
    perf = next((r for r in analytics.staff_performance({}, user_ids=[target.pk]) if r["user"].pk == target.pk), None)
    return render(request, "staff/staff_detail.html", {
        "target": target, "perf": perf,
        "leads_count": Lead.objects.filter(assigned_to=target).count(),
        "contacts_count": Contact.objects.filter(current_assigned_to=target, is_deleted=False).count(),
        "referred_count": Lead.objects.filter(reference_by=target).count(),
        "active_page": "staff",
    })
