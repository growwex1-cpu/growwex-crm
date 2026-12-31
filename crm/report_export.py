"""
Report exports: CSV, Excel (.xlsx), Word (.docx) and PDF, all built from ONE source - the dict returned by
``crm.bi.build_report`` - so every format shows exactly the numbers on the Reports page.

Rules
* Sections are declared once (``SECTIONS``) with the permission each needs; ``resolve_sections`` drops what the
  user may not export and rejects unknown names, so nothing unvalidated or unauthorised is ever written.
* A section with no data is left out of Word / PDF / Excel (no empty or misleading tables); a one-line note lists
  what was omitted. A CSV the user explicitly selected is always a valid file (header row, possibly no rows).
* Detail record sheets (leads, pending follow-ups) stream from the database in chunks and are capped
  (``DETAIL_ROW_CAP``); the cap is stated in the file when it applies. Word / PDF are summary documents.
* Files are generated in memory (BytesIO): no temporary files, no user input in file names or paths.
"""
import csv
import datetime
import io
import re
import zipfile
from pathlib import Path

from django.contrib.auth.models import User
from django.utils import timezone
from django.utils.text import slugify

from . import chartimg, followups
from .models import Contact, Lead, user_label

DETAIL_ROW_CAP = 20000      # keeps a worker's memory and the request time bounded on small hosting plans
BRAND_NAME = "Growwex CRM"
LOGO = Path(__file__).resolve().parent.parent / "static" / "img" / "growwex-logo-export.png"
FONT_DIR = chartimg.FONT_DIR
STATUS_COLORS = {"new": "#1D6BF3", "docs_pending": "#F2A516", "docs_complete": "#0EA5C6", "meeting_requested": "#7C4DDB",
                 "processing": "#4338CA", "approved": "#12A150", "rejected": "#E5484D"}   # same as the web charts
BLUE, NAVY, MUTED, ZEBRA, LINE = "1D6BF3", "0F1F4B", "5B6B8C", "F4F7FC", "DCE4F2"

# id -> (title, permission capability needed or None, detail?)
SECTIONS = {
    "summary": ("Executive summary", None, False),
    "status": ("Lead status distribution", None, False),
    "trend": ("Lead creation trend", None, False),
    "funnel": ("Conversion funnel", None, False),
    "transitions": ("Status transitions", None, False),
    "staff": ("Staff performance", None, False),
    "followups": ("Follow-up performance", None, False),
    "contacts": ("Contact analysis", None, False),
    "leads": ("Lead records", "leads_detail", True),
    "pending_followups": ("Pending follow-up records", "leads_detail", True),
}
SUMMARY_SECTIONS = [k for k, v in SECTIONS.items() if not v[2]]


class ExportError(ValueError):
    pass


def resolve_sections(raw, caps):
    """'all' / '' -> every section the user may export; otherwise a validated comma list."""
    allowed = [k for k, (_, cap, _) in SECTIONS.items() if cap is None or caps.get(cap)]
    raw = (raw or "all").strip().lower()
    if raw == "all":
        return allowed
    wanted = [x.strip() for x in raw.split(",") if x.strip()]
    if not wanted or len(wanted) > len(SECTIONS):
        raise ExportError("No report was selected.")
    for w in wanted:
        if w not in SECTIONS:
            raise ExportError("Unknown report selected.")
        if w not in allowed:
            raise PermissionError("You don't have permission to export that report.")
    return [k for k in SECTIONS if k in wanted]


def _clean(text):
    return str(text).replace("→", "to").replace("\u2192", "to")


def _pct(v):
    return "—" if v is None else f"{v:.1f}%"


def _delta_text(d):
    return "no prior data" if d is None else f"{d:+.1f}% vs previous period"


# --------------------------------------------------------------------------- tables
def tables(report, sections, user, f):
    """{section: {'title','headers','rows','note','number_formats'}} built from the report dict (detail = generators)."""
    k, out = report["kpis"], {}
    caps = report["caps"]
    for sec in sections:
        if sec == "summary":
            rows = [
                ["Reporting period", report["period"]["label"], f"{report['period']['days']} days"],
                ["Filters", f"{report['filters']['staff_label']} · {report['filters']['status_label']} · {report['filters']['source_label']}", ""],
                ["Total leads", k["total_leads"], _delta_text(k["delta"]["total_leads"])],
                ["New leads", k["new"], ""],
                ["Contacted leads", k["contacted"], f"{_pct(k['rates']['contact_rate'])} of leads"],
                ["Interested leads", k["interested"], f"{_pct(k['rates']['interest_rate'])} of leads"],
                ["Not interested leads", k["not_interested"], ""],
                ["Documents pending (status)", k["docs_pending"], ""],
                ["Documents complete (status)", k["docs_complete"], ""],
                ["Meeting requested", k["meeting"], ""],
                ["Processing", k["processing"], ""],
                ["Approved", k["approved"], _delta_text(k["delta"]["approved"])],
                ["Rejected", k["rejected"], ""],
                ["Approval rate (approved of decided)", _pct(k["rates"]["approval_rate"]), f"{k['approved']} approved / {k['rejected']} rejected"],
                ["Total contacts (all)", k["contacts_total"], ""],
                ["Contacts created in period", k["contacts_period"], _delta_text(k["delta"]["contacts_period"])],
                ["Follow-ups due today", k["fu_today"], "pending now"],
                ["Follow-ups overdue", k["fu_overdue"], "pending now"],
                ["Follow-ups upcoming", k["fu_upcoming"], "pending now"],
                ["Follow-ups completed", k["fu_completed"], _delta_text(k["delta"]["fu_completed"])],
                ["Follow-ups total (pending + completed)", k["fu_total"], ""],
            ]
            out[sec] = {"title": SECTIONS[sec][0], "headers": ["Metric", "Value", "Comparison / note"], "rows": rows,
                        "note": "Leads are counted from those created in the reporting period."}
        elif sec == "status":
            rows = [[r["label"], r["value"], (r["percent"] or 0) / 100.0] for r in report["status"]["rows"]]
            out[sec] = {"title": SECTIONS[sec][0], "headers": ["Status", "Leads", "Share"], "rows": rows if report["status"]["total"] else [],
                        "formats": {2: "0.0%"}}
        elif sec == "trend":
            t = report["trend"]
            grain = {"day": "Day", "week": "Week starting", "month": "Month"}[t["grain"]]
            rows = [[l, v] for l, v in zip(t["labels"], t["values"])]
            out[sec] = {"title": SECTIONS[sec][0], "headers": [grain, "Leads created"], "rows": rows if t["total"] else [],
                        "note": f"Previous equal period ({report['period']['prev_label']}): {t['prev_total']} leads."}
        elif sec == "funnel":
            fu = report["funnel"]
            rows = [[s["label"], s["value"], (s["percent"] or 0) / 100.0] for s in fu["stages"]]
            out[sec] = {"title": SECTIONS[sec][0], "headers": ["Milestone", "Leads", "% of leads created"],
                        "rows": rows if fu["total"] else [], "note": fu["note"], "formats": {2: "0.0%"}}
        elif sec == "transitions":
            tr = report["transitions"]
            rows = [[_clean(r["from"]), _clean(r["to"]), r["count"]] for r in tr["rows"]]
            out[sec] = {"title": SECTIONS[sec][0], "headers": ["From status", "To status", "Changes"], "rows": rows, "note": tr["note"]}
        elif sec == "staff":
            headers = ["Staff", "Leads assigned", "Leads created", "Contacted", "Interested", "Not interested", "Docs pending",
                       "Docs checklist complete", "Processing", "Approved", "Rejected", "Approval rate", "Contacts assigned",
                       "Contacts converted", "Follow-ups done", "Follow-ups overdue"]
            keys = ["name", "leads_assigned", "leads_created", "contacted", "interested", "not_interested", "docs_pending",
                    "docs_complete", "processing", "approved", "rejected", "approval_rate", "contacts_assigned",
                    "contacts_converted", "fu_done", "fu_overdue"]
            fmts = {11: "0.0%"}
            if caps.get("calls"):
                headers += ["Calls", "Answered calls", "Talk time"]
                keys += ["calls_total", "calls_answered", "talk_label"]
            if caps.get("attendance"):
                headers += ["Days present", "Hours worked", "Avg hours/day"]
                keys += ["att_days", "att_hours", "att_avg_hours"]
            rows = []
            for r in report["staff"]:
                row = []
                for key in keys:
                    v = r.get(key)
                    row.append((v / 100.0 if v is not None else None) if key == "approval_rate" else v)
                rows.append(row)
            out[sec] = {"title": SECTIONS[sec][0], "headers": headers, "rows": rows, "formats": fmts,
                        "note": "Leads follow the assigned-to owner; 'Leads created' counts who entered them. Approval rate = approved / (approved + rejected)."}
        elif sec == "followups":
            fu = report["followups"]
            rows = [["Due today", fu["today"]], ["Upcoming", fu["upcoming"]], ["Overdue", fu["overdue"]],
                    ["Completed in period", fu["completed"]]]
            total = fu["today"] + fu["upcoming"] + fu["overdue"] + fu["completed"]
            out[sec] = {"title": SECTIONS[sec][0], "headers": ["Follow-ups", "Count"], "rows": rows if total else [],
                        "note": "Pending buckets are the current state; completed counts are follow-ups marked done in the period."}
        elif sec == "contacts":
            c = report["contacts"]
            rows = [[s["label"], s["value"]] for s in c["statuses"] if s["value"]]
            rows += [["Total (period)", c["total_period"]], ["Conversion rate (converted / total)", _pct(c["conversion_rate"])]]
            out[sec] = {"title": SECTIONS[sec][0], "headers": ["Contacts", "Count"], "rows": rows if c["total_period"] else [],
                        "formats": {}, "note": "Contacts created in the period; conversion = contacts now in the 'Converted' status."}
        elif sec == "leads":
            out[sec] = _leads_detail(f, user)
        elif sec == "pending_followups":
            out[sec] = _pending_detail(f, user, caps)
    return out


def _person(first, last, username):
    return (f"{first or ''} {last or ''}".strip()) or (username or "")


def _leads_detail(f, user):
    from . import bi
    qs = bi.lead_cohort(f).order_by("created_at", "id")
    total = qs.count()
    status_label, interest_label = dict(Lead.STATUS_CHOICES), dict(Lead.INTEREST_CHOICES)
    fields = ("pk", "created_at", "customer_name", "contact_number", "status", "interest", "source",
              "assigned_to__first_name", "assigned_to__last_name", "assigned_to__username",
              "created_by__first_name", "created_by__last_name", "created_by__username",
              "loan_amount", "last_contacted", "next_followup_date")

    from tenancy.context import get_current_org_id
    from tenancy.prefixes import lead_prefix
    _lead_prefix = lead_prefix(get_current_org_id())

    def gen():
        for (pk, created, name, phone, status, interest, source, af, al, au, cf, cl, cu, loan, last, nxt) in \
                qs.values_list(*fields)[:DETAIL_ROW_CAP].iterator(chunk_size=2000):
            yield [f"{_lead_prefix}-{pk}", timezone.localtime(created).date(), name, phone,
                   status_label.get(status, status), interest_label.get(interest, "") if interest else "", source,
                   _person(af, al, au), _person(cf, cl, cu), float(loan) if loan is not None else None,
                   timezone.localtime(last).date() if last else None, nxt]
    note = f"Showing the first {DETAIL_ROW_CAP:,} of {total:,} leads." if total > DETAIL_ROW_CAP else ""
    return {"title": SECTIONS["leads"][0], "headers": ["Lead ID", "Created", "Customer", "Contact no.", "Status", "Interest",
                                                         "Source", "Assigned to", "Created by", "Amount", "Last contacted",
                                                         "Next follow-up"],
            "rows": gen, "count": min(total, DETAIL_ROW_CAP), "note": note, "dates": {1, 10, 11}, "formats": {9: "#,##0.00"}}


def _pending_detail(f, user, caps):
    from . import bi
    today = timezone.localdate()
    ok_l = followups.actionable_q(Lead)
    leads = bi._lead_followup_scope(f).filter(ok_l).select_related("assigned_to").order_by("next_followup_date", "id")
    contacts = bi._contact_followup_scope(f).filter(followups.actionable_q(Contact)).select_related("current_assigned_to").order_by("next_followup_date", "id") \
        if caps.get("contacts_detail") else Contact.objects.none()
    n = leads.count() + (contacts.count() if caps.get("contacts_detail") else 0)

    def bucket(d):
        return "Overdue" if d < today else ("Due today" if d == today else "Upcoming")

    def gen():
        sent = 0
        for lead in leads.iterator(chunk_size=2000):
            if sent >= DETAIL_ROW_CAP:
                return
            sent += 1
            yield ["Lead", lead.display_id, lead.customer_name, lead.contact_number,
                   user_label(lead.assigned_to) if lead.assigned_to_id else "", lead.next_followup_date, bucket(lead.next_followup_date)]
        if caps.get("contacts_detail"):
            for c in contacts.iterator(chunk_size=2000):
                if sent >= DETAIL_ROW_CAP:
                    return
                sent += 1
                yield ["Contact", f"C-{c.pk}", c.name, c.phone, user_label(c.current_assigned_to) if c.current_assigned_to_id else "",
                       c.next_followup_date, bucket(c.next_followup_date)]
    return {"title": SECTIONS["pending_followups"][0], "headers": ["Type", "ID", "Name", "Phone", "Assigned to", "Due date", "Bucket"],
            "rows": gen, "count": min(n, DETAIL_ROW_CAP), "dates": {5},
            "note": f"Showing the first {DETAIL_ROW_CAP:,} of {n:,}." if n > DETAIL_ROW_CAP else ""}


def _rows(section):
    rows = section["rows"]
    return rows() if callable(rows) else iter(rows)


def _has_rows(section):
    if callable(section["rows"]):
        return section.get("count", 0) > 0
    return bool(section["rows"])


# --------------------------------------------------------------------------- file names
def filename(kind, ext, report):
    """Server-built ASCII file name; no user text is ever put in it."""
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
    return f"growwex-{kind}-{report['period']['from']}_to_{report['period']['to']}-{stamp}.{ext}"


# --------------------------------------------------------------------------- CSV
def _csv_cell(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.4f}".rstrip("0").rstrip(".") if v != int(v) else str(int(v))
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.isoformat()
    s = str(v)
    # spreadsheet formula injection: a cell that starts with = + - @ would execute in Excel
    return "'" + s if s[:1] in ("=", "+", "@") or (s[:1] == "-" and not re.match(r"^-?\d+(\.\d+)?$", s)) else s


def write_csv(section, stream):
    w = csv.writer(stream, lineterminator="\r\n")
    w.writerow(section["headers"])
    for row in _rows(section):
        w.writerow([_csv_cell(v) for v in row])


def build_csv(tbls, report):
    """One section -> (bytes, filename, content_type). Several -> a ZIP of CSVs."""
    keys = [k for k in tbls if _has_rows(tbls[k]) or len(tbls) == 1]
    if len(keys) == 1:
        buf = io.StringIO()
        write_csv(tbls[keys[0]], buf)
        return buf.getvalue().encode("utf-8-sig"), filename(keys[0], "csv", report), "text/csv; charset=utf-8"
    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as z:
        for k in keys:
            buf = io.StringIO()
            write_csv(tbls[k], buf)
            z.writestr(f"{k}.csv", buf.getvalue().encode("utf-8-sig"))
    return mem.getvalue(), filename("reports", "zip", report), "application/zip"


# --------------------------------------------------------------------------- XLSX
def build_xlsx(tbls, report):
    from openpyxl import Workbook
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    head_fill = PatternFill("solid", fgColor=BLUE)
    head_font = Font(bold=True, color="FFFFFF", name="Calibri")
    thin = Side(style="thin", color=LINE)
    sheet_names = {"summary": "Summary", "status": "Lead Status", "trend": "Lead Trend", "funnel": "Funnel",
                   "transitions": "Status Transitions", "staff": "Staff Performance", "followups": "Follow-ups",
                   "contacts": "Contacts", "leads": "Lead Records", "pending_followups": "Pending Follow-ups"}
    omitted = []
    for key, sec in tbls.items():
        if not _has_rows(sec):
            omitted.append(sec["title"])
            continue
        ws = wb.create_sheet(sheet_names[key])
        top = 1
        if key == "summary" and LOGO.exists():
            img = XLImage(str(LOGO))
            img.width, img.height = 222, 44
            ws.add_image(img, "A1")
            ws.row_dimensions[1].height = 36
            top = 3
        ws.cell(row=top, column=1, value=f"{BRAND_NAME} — {sec['title']}").font = Font(bold=True, size=14, color=NAVY)
        ws.cell(row=top + 1, column=1, value=f"Period {report['period']['label']} · Generated {report['generated_at']}").font = Font(color=MUTED, size=9)
        hdr = top + 3
        for c, h in enumerate(sec["headers"], 1):
            cell = ws.cell(row=hdr, column=c, value=h)
            cell.fill, cell.font = head_fill, head_font
            cell.alignment = Alignment(wrap_text=True, vertical="center")
        ws.row_dimensions[hdr].height = 32
        widths = [len(str(h)) + 2 for h in sec["headers"]]
        fmts, dates = sec.get("formats", {}), sec.get("dates", set())
        r = hdr
        if callable(sec["rows"]):
            # record sheets can be thousands of rows: plain appends (no per-cell style objects), then format only the
            # few date / amount columns. Keeps time and memory bounded on a small host.
            for row in _rows(sec):
                r += 1
                ws.append([("'" + v if isinstance(v, str) and v[:1] in ("=", "+", "@") else v) for v in row])
                if r - hdr <= 400:
                    for c, v in enumerate(row, 1):
                        widths[c - 1] = min(max(widths[c - 1], len(str(v)) + 2 if v is not None else 0), 60)
            for c in range(len(sec["headers"])):
                fmt = fmts.get(c) or ("dd/mm/yyyy" if c in dates else None)
                if fmt:
                    for (cell,) in ws.iter_rows(min_row=hdr + 1, max_row=r, min_col=c + 1, max_col=c + 1):
                        cell.number_format = fmt
        else:
            for row in _rows(sec):
                r += 1
                for c, v in enumerate(row, 1):
                    if isinstance(v, str) and v[:1] in ("=", "+", "@"):
                        v = "'" + v
                    cell = ws.cell(row=r, column=c, value=v)
                    if (c - 1) in fmts and isinstance(v, (int, float)):
                        cell.number_format = fmts[c - 1]
                    elif (c - 1) in dates or isinstance(v, (datetime.date, datetime.datetime)):
                        cell.number_format = "dd/mm/yyyy"
                    elif isinstance(v, float):
                        cell.number_format = "#,##0.0"
                    elif isinstance(v, int):
                        cell.number_format = "#,##0"
                    cell.border = Border(bottom=thin)
                    if c <= len(widths) and r - hdr <= 400:
                        widths[c - 1] = min(max(widths[c - 1], len(str(v)) + 2 if v is not None else 0), 60)
                if r % 2 == 0:
                    for c in range(1, len(sec["headers"]) + 1):
                        ws.cell(row=r, column=c).fill = PatternFill("solid", fgColor=ZEBRA)
        for c, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(c)].width = max(10, w)
        ws.freeze_panes = ws.cell(row=hdr + 1, column=1 if key != "staff" else 2)
        ws.auto_filter.ref = f"A{hdr}:{get_column_letter(len(sec['headers']))}{r}"
        if sec.get("note"):
            ws.cell(row=r + 2, column=1, value=_clean(sec["note"])).font = Font(italic=True, color=MUTED, size=9)
        ws.sheet_view.showGridLines = False
        ws.page_setup.orientation = "landscape"
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
    if omitted and "Summary" in wb.sheetnames:
        ws = wb["Summary"]
        ws.cell(row=ws.max_row + 2, column=1, value="Not included (no data in this selection): " + ", ".join(omitted)).font = Font(italic=True, color=MUTED, size=9)
    if not wb.sheetnames:
        ws = wb.create_sheet("Report")
        ws["A1"] = "No data for the selected filters."
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# --------------------------------------------------------------------------- charts for PDF / DOCX
def chart_images(report, sections):
    """[(title, png_bytes)] for the sections selected; skips anything with nothing to draw."""
    out = []
    if "status" in sections:
        out.append(("Lead status distribution", chartimg.donut(report["status"]["rows"] and
                    [{"label": r["label"], "value": r["value"], "color": STATUS_COLORS.get(r["key"])} for r in report["status"]["rows"]], "Lead status distribution")))
    if "trend" in sections:
        t = report["trend"]
        series = [{"name": "Leads created", "values": t["values"]}]
        if t.get("prev_values"):
            series.append({"name": "Previous period", "values": t["prev_values"]})
        out.append(("Lead creation trend", chartimg.line(t["labels"], series, "Lead creation trend")))
    if "funnel" in sections:
        out.append(("Conversion funnel", chartimg.hbar(report["funnel"]["stages"], "Conversion funnel", show_percent=True)))
    if "staff" in sections and report["staff"]:
        names = [r["name"] for r in report["staff"]][:12]
        rows = report["staff"][:12]
        out.append(("Staff performance", chartimg.grouped_bars(names, [
            {"name": "Assigned", "values": [r["leads_assigned"] for r in rows]},
            {"name": "Contacted", "values": [r["contacted"] for r in rows]},
            {"name": "Approved", "values": [r["approved"] for r in rows]},
            {"name": "Rejected", "values": [r["rejected"] for r in rows]}], "Staff performance (leads)")))
    if "followups" in sections:
        fu = report["followups"]
        out.append(("Follow-up performance", chartimg.hbar([
            {"label": "Due today", "value": fu["today"]}, {"label": "Upcoming", "value": fu["upcoming"]},
            {"label": "Overdue", "value": fu["overdue"]}, {"label": "Completed (period)", "value": fu["completed"]}], "Follow-ups")))
    if "contacts" in sections and report["contacts"]["total_period"]:
        c = report["contacts"]
        out.append(("Contact analysis", chartimg.donut([{"label": s["label"], "value": s["value"]} for s in c["statuses"]],
                                                       "Contacts by status", unit="contacts")))
    return [(t, b) for t, b in out if b]


def column_chunks(sec, per=8):
    """
    Split a wide table into several narrower ones that each repeat the first column (the row label), so a 19-column
    staff table stays readable on a portrait page in PDF / Word. Nothing is dropped. Narrow tables come back whole.
    """
    n = len(sec["headers"])
    if n <= per + 1:
        return [sec]
    rows = list(_rows(sec))
    rest = list(range(1, n))
    size = per - 1
    out = []
    for i in range(0, len(rest), size):
        idx = [0] + rest[i:i + size]
        fm = {new: sec.get("formats", {})[old] for new, old in enumerate(idx) if old in sec.get("formats", {})}
        out.append({**sec, "headers": [sec["headers"][j] for j in idx], "rows": [[r[j] for j in idx] for r in rows], "formats": fm})
    return out


# --------------------------------------------------------------------------- PDF
def build_pdf(tbls, report, sections):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.platypus import (Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)

    pdfmetrics.registerFont(TTFont("DV", str(FONT_DIR / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont("DV-B", str(FONT_DIR / "DejaVuSans-Bold.ttf")))
    pdfmetrics.registerFontFamily("DV", normal="DV", bold="DV-B", italic="DV", boldItalic="DV-B")
    navy, blue, muted = colors.HexColor("#" + NAVY), colors.HexColor("#" + BLUE), colors.HexColor("#" + MUTED)
    H1 = ParagraphStyle("h1", fontName="DV-B", fontSize=22, leading=27, textColor=navy)
    H2 = ParagraphStyle("h2", fontName="DV-B", fontSize=13, leading=17, textColor=navy, spaceBefore=14, spaceAfter=6)
    BODY = ParagraphStyle("b", fontName="DV", fontSize=9, leading=12.5, textColor=navy, alignment=TA_LEFT)
    SMALL = ParagraphStyle("s", fontName="DV", fontSize=7.5, leading=10, textColor=muted)
    CELL = ParagraphStyle("c", fontName="DV", fontSize=7.5, leading=9.5, textColor=navy)
    CELLB = ParagraphStyle("cb", parent=CELL, fontName="DV-B", textColor=colors.white)

    class NumberedCanvas(rl_canvas.Canvas):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for st in self._pages:
                self.__dict__.update(st)
                self.setFont("DV", 7.5)
                self.setFillColor(muted)
                self.setStrokeColor(colors.HexColor("#" + LINE))
                self.line(18 * mm, 15 * mm, A4[0] - 18 * mm, 15 * mm)
                self.drawString(18 * mm, 10 * mm, f"{BRAND_NAME} · Confidential · Generated {report['generated_at']}")
                self.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {self._pageNumber} of {total}")
                super().showPage()
            super().save()

    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=20 * mm,
                            title=f"{BRAND_NAME} — Business report", author=BRAND_NAME)
    width = A4[0] - 36 * mm
    story = []
    if LOGO.exists():
        story.append(Image(str(LOGO), width=62 * mm, height=62 * mm * 176 / 888, hAlign="LEFT"))
    story += [Spacer(1, 10), Paragraph("Business Performance Report", H1), Spacer(1, 4),
              Paragraph(f"Reporting period: <b>{report['period']['label']}</b> ({report['period']['days']} days)", BODY),
              Paragraph(f"Filters: {report['filters']['staff_label']} · {report['filters']['status_label']} · {report['filters']['source_label']}", BODY),
              Paragraph(f"Organization: {BRAND_NAME} · Generated {report['generated_at']}", SMALL), Spacer(1, 8)]
    rule = Table([[""]], colWidths=[width], rowHeights=[2])
    rule.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), blue)]))
    story += [rule]

    # KPI cards
    k = report["kpis"]
    cards = [("Total leads", k["total_leads"]), ("Contacted", k["contacted"]), ("Interested", k["interested"]),
             ("Approved", k["approved"]), ("Rejected", k["rejected"]), ("Total contacts", k["contacts_total"]),
             ("Follow-ups overdue", k["fu_overdue"]), ("Follow-ups completed", k["fu_completed"])]
    if "summary" in sections:
        cells = [[Paragraph(f"<font size=15><b>{v:,}</b></font><br/><font size=7 color='#{MUTED}'>{l}</font>", BODY)
                  for l, v in cards[i:i + 4]] for i in (0, 4)]
        kt = Table(cells, colWidths=[width / 4] * 4, rowHeights=[40, 40])
        kt.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#" + LINE)), ("INNERGRID", (0, 0), (-1, -1), 0.6, colors.HexColor("#" + LINE)),
                                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#" + ZEBRA)), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                ("LEFTPADDING", (0, 0), (-1, -1), 10)]))
        story += [Spacer(1, 12), kt]

    def table(sec):
        headers = [Paragraph(_clean(h), CELLB) for h in sec["headers"]]
        data = [headers]
        fmts = sec.get("formats", {})
        for row in _rows(sec):
            cells = []
            for i, v in enumerate(row):
                if i in fmts and isinstance(v, (int, float)):
                    v = f"{v * 100:.1f}%" if fmts[i] == "0.0%" else v
                elif v is None:
                    v = "—"
                elif isinstance(v, float):
                    v = f"{v:,.1f}"
                elif isinstance(v, int):
                    v = f"{v:,}"
                elif isinstance(v, (datetime.date, datetime.datetime)):
                    v = v.strftime("%d/%m/%Y")
                cells.append(Paragraph(_clean(v).replace("&", "&amp;").replace("<", "&lt;"), CELL))
            data.append(cells)
        n = len(sec["headers"])
        first = 0.22 if n > 4 else 0.45
        cw = [width * first] + [width * (1 - first) / (n - 1)] * (n - 1) if n > 1 else [width]
        t = Table(data, colWidths=cw, repeatRows=1)
        st = [("BACKGROUND", (0, 0), (-1, 0), blue), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
              ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#" + LINE)),
              ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        for r in range(2, len(data), 2):
            st.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor("#" + ZEBRA)))
        t.setStyle(TableStyle(st))
        return t

    charts = dict(chart_images(report, sections))
    chart_for = {"status": "Lead status distribution", "trend": "Lead creation trend", "funnel": "Conversion funnel",
                 "staff": "Staff performance", "followups": "Follow-up performance", "contacts": "Contact analysis"}
    omitted = []
    for key in sections:
        sec = tbls.get(key)
        if sec is None or SECTIONS[key][2]:
            continue
        if not _has_rows(sec):
            omitted.append(sec["title"])
            continue
        block = [Paragraph(sec["title"], H2)]
        png = charts.get(chart_for.get(key))
        if png:
            block.append(Image(io.BytesIO(png), width=width * 0.92 if key in ("trend", "staff") else width * 0.84,
                               height=(width * 0.92 if key in ("trend", "staff") else width * 0.84) * (0.43 if key in ("trend", "staff") else 0.53 if key == "status" else 0.36 if key == "funnel" else 0.45)))
            block.append(Spacer(1, 6))
        story.append(KeepTogether(block))
        parts = column_chunks(sec)
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            flow = [table(part), Spacer(1, 6)]
            if last and sec.get("note"):
                flow.append(Paragraph(_clean(sec["note"]), SMALL))
            story.append(KeepTogether(flow) if len(part["rows"]) <= 14 else flow[0])
            if len(part["rows"]) > 14:
                story.extend(flow[1:])
    if omitted:
        story += [Spacer(1, 10), Paragraph("Not included (no data in this selection): " + ", ".join(omitted), SMALL)]
    doc.build(story, canvasmaker=NumberedCanvas)
    return out.getvalue()


# --------------------------------------------------------------------------- DOCX
def build_docx(tbls, report, sections):
    from docx import Document
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    doc = Document()
    sec0 = doc.sections[0]
    sec0.page_width, sec0.page_height = Cm(21), Cm(29.7)
    sec0.left_margin = sec0.right_margin = Cm(1.8)
    sec0.top_margin, sec0.bottom_margin = Cm(2), Cm(1.8)
    st = doc.styles["Normal"]
    st.font.name, st.font.size = "DejaVu Sans", Pt(9.5)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), "DejaVu Sans")
    for name, size in (("Heading 1", 16), ("Heading 2", 13)):
        h = doc.styles[name]
        h.font.name, h.font.size, h.font.bold = "DejaVu Sans", Pt(size), True
        h.font.color.rgb = RGBColor.from_string(NAVY)
        h.element.rPr.rFonts.set(qn("w:eastAsia"), "DejaVu Sans")

    # header: logo + confidentiality; footer: page numbers
    hp = sec0.header.paragraphs[0]
    if LOGO.exists():
        hp.add_run().add_picture(str(LOGO), width=Cm(4.2))
    hp.add_run("\t\tBusiness Performance Report").font.size = Pt(8)
    fp = sec0.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = fp.add_run(f"{BRAND_NAME} · Confidential · Generated {report['generated_at']} · Page ")
    r.font.size = Pt(8)
    for instr in ("PAGE", None, "NUMPAGES"):
        run = fp.add_run(" of " if instr is None else "")
        run.font.size = Pt(8)
        if instr:
            for t, txt in (("begin", None), (None, instr), ("end", None)):
                if t:
                    el = OxmlElement("w:fldChar")
                    el.set(qn("w:fldCharType"), t)
                else:
                    el = OxmlElement("w:instrText")
                    el.set(qn("xml:space"), "preserve")
                    el.text = txt
                run._r.append(el)

    doc.add_heading("Business Performance Report", level=0)
    p = doc.add_paragraph()
    p.add_run("Reporting period: ").bold = True
    p.add_run(f"{report['period']['label']} ({report['period']['days']} days)")
    p = doc.add_paragraph()
    p.add_run("Filters: ").bold = True
    p.add_run(f"{report['filters']['staff_label']} · {report['filters']['status_label']} · {report['filters']['source_label']}")
    p = doc.add_paragraph()
    p.add_run("Organization: ").bold = True
    p.add_run(f"{BRAND_NAME} · Generated {report['generated_at']}")

    def shade(cell, hexcolor):
        tcPr = cell._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), hexcolor)
        tcPr.append(shd)

    def add_table(sec):
        headers = sec["headers"]
        t = doc.add_table(rows=1, cols=len(headers))
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        t.style = "Table Grid"
        for i, h in enumerate(headers):
            c = t.rows[0].cells[i]
            c.text = ""
            c.paragraphs[0].paragraph_format.space_before = c.paragraphs[0].paragraph_format.space_after = Pt(3)
            run = c.paragraphs[0].add_run(_clean(h))
            run.bold, run.font.size, run.font.color.rgb = True, Pt(8), RGBColor(255, 255, 255)
            shade(c, BLUE)
        fmts = sec.get("formats", {})
        for ri, row in enumerate(_rows(sec)):
            cells = t.add_row().cells
            for i, v in enumerate(row):
                if i in fmts and isinstance(v, (int, float)):
                    v = f"{v * 100:.1f}%"
                elif v is None:
                    v = "—"
                elif isinstance(v, float):
                    v = f"{v:,.1f}"
                elif isinstance(v, int):
                    v = f"{v:,}"
                elif isinstance(v, (datetime.date, datetime.datetime)):
                    v = v.strftime("%d/%m/%Y")
                cells[i].text = ""
                cells[i].paragraphs[0].paragraph_format.space_before = cells[i].paragraphs[0].paragraph_format.space_after = Pt(2)
                run = cells[i].paragraphs[0].add_run(_clean(v))
                run.font.size = Pt(8)
                if ri % 2:
                    shade(cells[i], ZEBRA)
        # repeat header row on each page
        trPr = t.rows[0]._tr.get_or_add_trPr()
        el = OxmlElement("w:tblHeader")
        el.set(qn("w:val"), "true")
        trPr.append(el)
        return t

    charts = dict(chart_images(report, sections))
    chart_for = {"status": "Lead status distribution", "trend": "Lead creation trend", "funnel": "Conversion funnel",
                 "staff": "Staff performance", "followups": "Follow-up performance", "contacts": "Contact analysis"}
    omitted = []
    for key in sections:
        sec = tbls.get(key)
        if sec is None or SECTIONS[key][2]:
            continue
        if not _has_rows(sec):
            omitted.append(sec["title"])
            continue
        doc.add_heading(sec["title"], level=1)
        png = charts.get(chart_for.get(key))
        if png:
            doc.add_picture(io.BytesIO(png), width=Cm(15.5 if key in ("trend", "staff") else 13))
            doc.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        for part in column_chunks(sec):
            add_table(part)
            doc.add_paragraph()
        if sec.get("note"):
            n = doc.add_paragraph(_clean(sec["note"]))
            n.runs[0].font.size, n.runs[0].italic = Pt(7.5), True
    if omitted:
        n = doc.add_paragraph("Not included (no data in this selection): " + ", ".join(omitted))
        n.runs[0].font.size = Pt(7.5)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
