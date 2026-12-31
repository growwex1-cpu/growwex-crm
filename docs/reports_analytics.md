# Reports & Performance Analytics (business-intelligence upgrade)

## What was built
**Reports** (`/reports/`) - KPI dashboard, interactive charts, filters, and PDF / Word / Excel / CSV downloads.
**Performance analytics** (`/analytics/`) - three workspaces: Executive overview, Staff analytics (comparison charts, table, individual view), Business trends. The original combined leads+contacts staff table and the Document report link are kept.

### Reports implemented
15 KPI cards (Total / New / Contacted / Interested / Not interested leads, Documents pending / complete, Meeting requested, Processing, Approved, Rejected, Total contacts, Total / Completed / Overdue follow-ups) with comparison vs the previous equal period (only when that period has data) and sparklines (leads, contacts, completed follow-ups). Charts: lead-status donut with counts and percentages, lead-creation line (day / week / month, previous-period overlay for day view), conversion funnel, approved vs rejected, status transitions, follow-up buckets, follow-up completion trend, staff comparison, contacts by status, contacts added vs converted.
Filters: date range (+ quick ranges), staff, lead status, lead source, trend granularity; Apply / Reset; the same filters drive the exports.
### Analytics implemented
Executive overview (lead generation, lead -> approved, approval rate, contact rate, follow-up efficiency, contact -> lead, business activity; trend, status, funnel, approvals, activity charts). Staff analytics (assigned, created, contacted, interested, not interested, docs pending / checklist complete, processing, approved, rejected, follow-ups done / overdue, calls and talk time, attendance days and hours - calls / attendance only for roles with `calling_view` / `attendance_view_all`; staff comparison, follow-up, approval, calling and hours charts; individual view via the Staff filter). Business trends (daily / weekly / monthly leads, cohort conversion rate, stacked status trend, approvals, follow-up completion, staff productivity, contact growth).

## Definitions (so numbers can be audited)
* Cohort = leads **created** in the period. Staff filter = **assigned owner** (`Lead.assigned_to`); "Leads created" per staff = `created_by`. They are different and shown separately. Contacts follow `current_assigned_to`.
* Contacted = `last_contacted` set. Interested / Not interested = `Lead.interest` (separate from `Lead.status`).
* Follow-ups: pending buckets (today / upcoming / overdue) are the live state from `followups.actionable_q` (Not interested / Rejected / closed leave the queue); Completed = follow-ups marked done in the period (`Activity kind=followup`). Total follow-ups = pending now + completed in period.
* Approval rate = approved / (approved + rejected). Funnel milestones are counted independently (not nested).
* Transitions and approval trends come from status-change history; leads created or imported with a status have no transition entry.
* There is **no organization/tenant model** in this application (one company per deployment), so there is nothing to isolate between organizations; access is by CRM permission.

## Access control (enforced on the server)
Reports, Analytics, the JSON feed and every export need `analytics_view`. Record-level sections (Lead records, Pending follow-up records) additionally need `leads_export` (contact rows: `contacts_export`); calls and attendance columns need their own permissions. "All reports" silently omits what the role may not export; asking explicitly for a forbidden section returns 403. Export parameters are validated (format, section names, dates, staff id, status); invalid input never produces a file. File names are built by the server only (no user text). Responses are `Cache-Control: private, no-store` and `X-Content-Type-Options: nosniff`; each export is written to the Audit Log. Files are generated in memory (no temp files).

## Exports
PDF (ReportLab): logo, title, period, filters, generated time, KPI cards, charts, styled tables, page numbers, footer. Word: logo header, headings, KPI table, charts, tables, page-number field. Excel: Summary (with logo), Lead Status, Lead Trend, Funnel, Status Transitions, Staff Performance, Follow-ups, Contacts, Lead Records, Pending Follow-ups; styled headers, widths, freeze panes, filters, number / date formats. CSV: UTF-8 (BOM, opens correctly in Excel), RFC-4180 quoting, formula-injection neutralised; "all reports" = ZIP of CSVs. Empty sections are omitted and listed in a note. The logo is the application's own SVG rendered 1:1 to `static/img/growwex-logo-export.png`.
Detail sheets are capped at 20,000 rows (stated in the file).

## Performance design
All figures are database aggregates (about 33 queries, none per staff member). Date filters are index-friendly range comparisons. Results are cached 60 s and dropped immediately by model signals (leads, contacts, assignments, activity, calls, attendance). The pages poll the JSON feed once a minute, only while the tab is visible, and only redraw when data changed. Migration `0026_reporting_indexes` adds 3 indexes.

## Deployment
`pip install -r requirements.txt` (adds Pillow, reportlab, python-docx), `python manage.py migrate` (0026, indexes only), `collectstatic` (adds Chart.js 4.4.7, MIT, vendored; no CDN). Tests need `pip install -r requirements-dev.txt` (pypdf). The cache is per process (LocMem): with several workers an invalidation reaches only the worker that handled the change, so other workers refresh within the 60 s TTL.
