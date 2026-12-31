# Growwex Engage AI — Phase 02: Dashboard & Overview (implementation report, rev 2 after review)

## 0. Status: read first
Built in the claude.ai chat sandbox (no Django, no network, no Claude Code). **Nothing below was executed under Django.**
Phase 01 is also still unverified (its `check`/tests have not been run by anyone yet). Specifically:
- **Executed:** Python `py_compile` on all new/changed Python; Node syntax check of JS (unchanged this phase); template
  tag balance check; Chromium layout QA of the dashboard **rendered by a throwaway Jinja2 stand-in with hand-built
  sample data** (not Django, not real data).
- **NOT executed:** `manage.py check`, `makemigrations --check`, the existing 1,074 tests, the Phase 01 Engage tests,
  the new Phase 02 tests, any real Django-rendered browser session, MCP checks. Run `scripts\verify_phase01.ps1`
  (or `.sh`) first, then `python manage.py test engage --settings=kota_money.settings_test`.
Screenshots delivered are stand-in renders with sample numbers (e.g. "12,843 contacts") and must not be read as real output.

## 1. What data really exists (verified in source)
Only the CRM's **contacts** (`Contact`, with `created_at`, soft-delete flag, assignment/reference visibility) and
**audience segments** (`Segment`, `ContactSegment`). There are **no** WhatsApp, email, campaign, workflow, automation,
integration or Engage event tables anywhere in the codebase, and Phase 02 deliberately creates none. Consequences:
| Requested item | Phase 02 result |
|---|---|
| 1-5, 7, 8 (WhatsApp total/delivered/failed, email campaigns, emails sent, active workflows, pending automation) | Shown as "—" with a **Coming soon** badge. Never 0, never invented. If a module is later marked AVAILABLE with no data provider it shows **Not connected**. |
| 6 Contacts / audience | **Live.** Total, added in range, active segment count, % change vs the previous equal-length period (only when previous > 0). |
| Charts | One live chart: **Audience growth** (new contacts per day, hourly for "Today"). Delivery vs failure, WhatsApp/email activity, campaign performance and workflow execution are Coming soon placeholders. |
| Recent activity | Real events only: **audience segment created** (name, time, creator, active/inactive). Capped at 10. Other event types (campaign, message, workflow, integration, automation failure) have no source yet. |
Note: `BackgroundJob`/`AuditLog` are CRM import/sync/audit data, not Engage automation, so they are intentionally not presented as "automation tasks".

## 2. Architecture
- `engage/dashboard.py`: pure data layer. `resolve_range()` (Today / 7d / 30d / custom, validated, max 92 days, bad input
  falls back to 7d with a visible notice), `contacts_summary()` (3 queries total regardless of data size: one aggregate,
  one grouped series, one segment count), `build_bar_chart()`, `recent_activity()`, `build_dashboard()`.
- **Provider registry** for later phases: `register_kpi_provider`, `register_chart_provider`, `register_activity_provider`.
  A provider that raises is logged and shown as "Unavailable"; it cannot break the page.
- Contacts use `crm.access.visible_contacts(user)`, the same function as the CRM contacts list, so assignment/reference
  rules are inherited unchanged. Users without `contacts_view`/`contacts_view_all`/admin see **Restricted** instead of
  numbers, and the contacts chart and segment activity are withheld server-side.
- Charts are **server-rendered inline SVG** (no Chart.js, no new JS, no dependency), themed with `--eg-chart-*` tokens
  so light/dark both work, with a "View as table" fallback for accessibility. Chart.js already exists in the project but
  would add ~200 KB for one bar chart on low-resource hosting.
- Filtering is plain GET links/form (works without JS). No caching (user-scoped data; the queries are cheap).
  No async loading was added because the page costs a handful of indexed queries; revisit when real modules register.
- Permissions: view still guarded by `engage_view`. Integrations/Settings tiles and actions are **Restricted with no URL**
  for members; verified by tests (not executed) that their URLs are absent from member HTML. Planned module pages keep
  their Phase 01 `engage_manage` server-side 403.

## 3. Review corrections (rev 2)
### 3.1 Segment visibility (audited, then tightened)
CRM rule (read from `views_segments.py`, `access.py`): any user with `segments_manage`, `contacts_view` or
`contacts_view_all` (admin implicit) may open the segment list. Managers (`access.can_manage_segments`) see every segment
with full counts. Everyone else sees **every segment name** but counts scoped to `access.visible_contacts`; the CRM list
template also shows creator and date to staff. Rev 1 of the dashboard counted **all** active segments and showed **creator
names** to anyone with contact access, which did not match the CRM's scoped counts. Now (`dashboard.visible_segments`):
- managers: all segments (same as the CRM for them);
- other users with contact access: only segments containing at least one contact they can see (soft-deleted contacts
  excluded). **This is intentionally stricter than the CRM list**, which exposes all segment names; relax it in that one
  function if you prefer the CRM behaviour;
- creator name shown to managers only; users with no contact access and no `segments_manage` see nothing.
The segment count KPI note and recent segment activity both use this single function.
### 3.2 Module registry aligned (`engage/navigation.py`)
Overview + the 17 intended modules, grouped WhatsApp (Cloud API, Template Manager, Campaigns, CRM Follow-up Reminders,
Unified Inbox), Email (Email Marketing, Email Inbox), AI Studio (Rule-Based Chatbot, Agentic AI, Adaptive AI, Knowledge
Base), Automation (Workflow Builder, AI Workflow Generator, Templates Library), Management (Analytics, Integrations,
Settings). Integrations and Settings stay admin-only. Nothing was implemented: all 17 remain planned pages.
Routes: slugs of the 13 modules that map 1:1 were **kept** (`whatsapp-templates` now labelled Template Manager,
`whatsapp-inbox` Unified Inbox, `email-campaigns` Email Marketing, `chatbots` Rule-Based Chatbot). New slugs:
`whatsapp-cloud-api`, `crm-followup-reminders`, `ai-workflow-generator`, `templates-library`. Four Phase 01 pages are not in
the intended list and now **302-redirect** (login and permission still enforced): `email-templates` to Email Marketing,
`workflow-templates` to Templates Library, `execution-history` to Workflow Builder, `contacts-audiences` to the overview
(contacts remain in the CRM). WhatsApp KPIs/charts are now attributed to the Cloud API module for their Coming soon state.
Sidebar labels now wrap instead of truncating.
### 3.3 Dashboard logic review (code read-through; no Django run)
- Date ranges: presets, swap, future start, future end, 92-day cap and bad input all handled without exceptions; previous
  period is the adjacent equal-length window; "Today" is hourly. No defect found.
- KPI maths: delta only when previous > 0; contact numbers come from one aggregate. No defect found.
- **Defect fixed:** a chart provider returning a wrong-length or non-numeric series, or an activity provider returning
  non-`ActivityItem` objects, would have raised outside the try/except and returned HTTP 500. Series and items are now
  validated; bad data shows "Unavailable" and logs. (KPI providers were already contained.)
- N+1: three contact queries + one segment count + one activity query regardless of row counts; `has_perm` is cached per
  request by both auth backends; the activity query uses `select_related`. A test compares query counts across data sizes
  (not executed).
- No sample data in the dashboard path: placeholders are "—" plus a badge. The only sample numbers live on the separate,
  clearly labelled `/engage/design-system/` reference page (reachable by anyone with `engage_view`).

## 4. Files
Added: `engage/dashboard.py`, `engage/tests_dashboard.py`, `templates/engage/partials/dash_kpi.html`,
`templates/engage/partials/dash_chart.html`, `docs/engage_phase02.md`.
Modified: `engage/views.py` (dashboard view; legacy-slug redirects), `engage/navigation.py` (registry alignment + `LEGACY_SLUGS`), `engage/dashboard.py` (segment scoping, provider validation, module attribution),
`templates/engage/overview.html` (rewritten), `static/engage/css/engage.css` (new section 14), `engage/tests.py`
(Phase 01 assertions updated: "Coming soon", live-KPI list, new sidebar labels).
Unchanged: all CRM code, models, migrations (no new migration), roles, `base.html`, attendance middleware, JS, icons.
Dependencies: none added.

## 5. Tests written (NOT executed). Rev 2 adds: segment scoping (member/admin/manager/creator/soft-deleted), registry labels, grouping, routes, redirects and their auth, malformed providers, no sample numbers.
`engage/tests_dashboard.py`: range parsing (presets, swapped, invalid, future, 92-day cap, previous period), empty
database, no fake numbers/charts, KPI order, total/added/delta (up, down, none), zero-filled aligned series, hourly
"Today", filters changing numbers, invalid custom notice, member scoping vs admin, no-contacts-permission withholding,
admin-only tiles restricted, whole registry covered, quick actions never link to unbuilt modules, recent activity
(actor/status/limit/permission), failing KPI/chart/activity providers contained, registered providers displayed,
Not-connected state, **query count independent of row counts (N+1)**, CRM visibility regression.

## 6. Browser QA actually done (stand-in renderer, sample data, Chromium)
Widths 320, 375, 390, 430, 768, 1024, 1366, 1920 x light/dark x 5 scenarios (populated, empty, restricted member,
Today/hourly, custom with notice): no page-level horizontal overflow, no console errors, no touch target under 32px on
phones. Screenshots inspected: desktop light populated, mobile dark top, desktop sidebar with the new module names. **Not done:** real Django pages, real data,
other browsers, contrast tooling, Lighthouse.

## 7. Known limitations / pending
- Only contacts data exists; every other card is intentionally "Coming soon".
- Custom ranges capped at 92 days (chart readability). "Today" is hourly; other ranges daily.
- Percent changes only for contacts-added; need previous > 0.
- Dashboard is not auto-refreshing; no export; no per-user preferences.
- Single-tenant architecture unchanged (no organization isolation exists or is claimed).
- Everything in section 0 under NOT executed.

## 8. Run locally
    pip install -r requirements.txt
    python manage.py check --settings=kota_money.settings_test
    python manage.py test engage --settings=kota_money.settings_test
    python manage.py test --settings=kota_money.settings_test
    python manage.py runserver        # then open /engage/ as an admin or a user granted "Open the Engage AI workspace"
No migration is needed for Phase 02 (Phase 01's 0027 is still required).
