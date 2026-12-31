# Universal 10-record pagination: test report

Rule: every listing returns at most **10** records, enforced by the backend (`crm.filters.PAGE_SIZE = 10`, one constant shared with the Platform console). `per_page`, `page_size`, `pagesize`, `limit`, `size`, `page_length`, `all` in the query string or body are ignored; no "All" option; Load-more and the page-size selector were removed; page links never carry size parameters; bad page numbers fall back to page 1; the last page may be short; nothing is invented.

## Listings converted / verified
Leads (All, My), Contacts, Follow-ups (each section: leads and contacts separately, plus waiting list), Staff, Staff attendance (day and range), My attendance history, Attendance devices, Calling dashboard (calls and staff cards), Calling devices, Privileged numbers, Activity board (staff and inactivity periods), Audit log, Imports list and import error pages, Holidays, Roles, Segments (list and members), Document types, Requirement categories, Performance report tables (BI and legacy), Document analytics tables, lazy detail panels (lead timeline, assignments, checklist history, contact history and timeline: in-panel Prev/Next), all Platform Owner listings (organisations, users, subscriptions, packages, payments, activity). Hard slices elsewhere were capped at <= 10 (import errors, ops history).

## Automated tests: `crm/tests_pagination_universal.py` (24) + platform test (1)
27 seeded rows -> pages of 10/10/7. Each test tries every size-evasion parameter, walks all pages and asserts: <= 10 per page, correct total, last page short, **no duplicate and no skipped record**, filters (and sort) preserved in Prev/Next links, "rows" fragment capped, no size parameter in links. A **source guard** fails the build if any module adds its own `Paginator`/page size or reads a client page size, and if a template offers a page-size choice or "All" (this is what covers future modules). Results: all pass (SQLite and PostgreSQL). Existing tests that assumed 25/50 per page were updated to 10 (performance, assignee filter, holidays, staff attendance, summary sync).

## Not paginated / open (see PHASE2_KNOWN_ISSUES.md)
- Requirement and field rows nested under a category (categories are paginated).
- Per-record attendance-event detail list.
- Fixed-category breakdown tables in `reports.html` (status counts) and dashboard widgets (each <= 10 by design).
- n8n machine endpoints (`/api/automation/...`, `/api/leads/`): not UI listings; paginating them would break existing workflows.
- **No browser/UI check was done**: pager layout, the rebuilt Follow-ups page and the in-panel pagers need human sign-off.
