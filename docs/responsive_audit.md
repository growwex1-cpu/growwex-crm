# Responsive design audit & repair

Scope: HTML/CSS/JS only. No Python, models, migrations, APIs, attendance or report calculations were touched.

## Root causes found and fixed
| Reported defect | Root cause | Fix |
|---|---|---|
| Roles & Permissions: Description / Permissions / Staff / Status / actions overlap | Global `.data-table td { white-space: nowrap }` + an inline `max-width` on the description cell: text could not wrap, so it spilled over neighbouring cells | New opt-in `.cell-wrap` / `.dense` / `.col-end` table utilities; roles table uses them (wrapping description, right-aligned actions). A stray `position:absolute` header label escaped the scroll container and caused page overflow at 1024-1100px: `.table-scroll` is now `position: relative` |
| Convert Contact to Lead: name broken into narrow lines | `.alert` was always `display:flex`; with no icon, each text node / `<strong>` became its own narrow flex item | `.alert` is a normal block; only alerts with an icon (`.alert:has(> .icon)`) are flex. Fixes every alert in the app that mixes text and `<strong>`/links |
| Staff Attendance mobile: cramped two-column cards, names/e-mails wrapping | Card mode forced two ~150px columns on every phone width | Phones: single-column "label \| value" rows with a title row; 421-560px: two-column details (`rt-details`); first column auto-titled (`rt-title`) |
| Lead detail at 320px: value squeezed into a 54px sliver | `.kv-grid dd { flex: 1 1 0 }` next to a long label | flex-basis 9em: a long label now leaves the value on its own line |
| Dashboard pipeline list slightly wider than its card | negative row margins applied to children, not the list | margin moved to the list (`dashboard.css`) |
| Analytics / Calling: 14-column cards, stacked date filters | no compact metric layout; filter form single column | `rt-metrics` tile grid (3 columns) and a two-column From/To `date-range` form |
| Settings: heading touching paragraph | no heading margin inside forms | spacing rule |
| Mobile safe-area / bottom navigation | see `static/css/style.css` topbar/bottom-nav rules | safe-area insets applied |

## Changed files (vs Growwex_CRM_ATTENDANCE_AUTOMATION.zip) - 8, all front-end
static/css/style.css, static/css/dashboard.css, static/js/responsive_tables.js, templates/roles/role_list.html, templates/attendance/admin_dashboard.html, templates/analytics/performance.html, templates/analytics/documents.html, templates/calling/dashboard.html

## How it was verified
Playwright + Chrome 131 (headless) against the real app (Django dev server, SQLite demo DB with deliberately long names/e-mails), logged in as Admin, as a Staff user, and logged out.
65 URLs x 9 widths (320, 375, 390, 430, 768, 1024, 1280, 1440, 1920) per run. Per page the crawler measured: document horizontal overflow; any element extending past the viewport outside a scroll container; text spilling out of its box; adjacent table cells whose text overlaps; text columns squeezed into <80px with 4+ lines; and screenshots at 390 and 1440.
* BEFORE (this repo before the fixes): 585 page x width loads - 341 spill + 32 overlapping-cell + 4 narrow-wrap findings, on Roles, Dashboard, Staff dashboard, Lead detail and Convert pages.
* AFTER: 576 loads - 0 findings, 0 page overflow, 0 load errors.
Known detector note: the card-mode "Select all" table header (`th`, text drawn by `::after`) is reported by the box-spill probe on list pages; screenshots confirm it renders correctly, so those probe hits are excluded.
Screenshots: Growwex_responsive_screenshots.zip (before/ after/ key_pairs/).

## Limitations
* The audit is automated plus visual review of the key pages; it does not replace a pass on real iOS/Android devices (safe-area insets and the on-screen keyboard cannot be emulated faithfully in desktop Chrome).
* Only Chrome was used (no Firefox/WebKit).
* Pages needing special data were not all reachable: the Import wizard steps after upload, modal dialogs that open only after interaction, and the Android API are not covered by the crawler.
* shadcn/ui, 21st.dev and Figma MCPs were not available to this environment (see the earlier MCP report); patterns were applied by hand in plain CSS, no React.
* Lists keep their always-expanded filter panels on phones (long pages on All Leads); collapsing them is a possible future improvement.
* `/attendance/devices/new/` is POST-only (HTTP 405 on GET, by design) and was excluded from the crawl.
* static files must be re-collected on deploy (`collectstatic`, already in build.sh).

## Regression tests (Django, SQLite, every module run separately on the final tree)
All 31 modules pass (1,021 tests) except ONE pre-existing error that fails identically on the original untouched project:
`crm.tests_roles_permissions.ExportImportBulkTests.test_export_contains_only_visible_records` (reads `.content` of a streaming response).
`tests_dashboard_sparklines` failed 5 tests in an earlier run on the ORIGINAL project and passed on this run: it is clock/day-boundary dependent (not related to this change).
