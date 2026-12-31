# Growwex redesign - phase 1 (branding + shell + dashboard)

Changed: kota_money/context_processors.py (BRAND config), templates/base.html, templates/auth/auth_base.html,
templates/dashboard/dashboard.html, all page <title>s (use {{ BRAND.product }}), password-reset email/subject,
crm/views.py dashboard() (read-only pipeline/follow-up context), static/css/growwex.css, static/img/*.
Untouched on purpose: DB, migrations, n8n/Android API contracts, "Kota Money Activity Warning" (asserted in tests),
export filename prefixes (kota-money-*; asserted in tests), Code.gs, internal module names.
NOT verified: Django was unavailable in the build sandbox - run `python manage.py test` and open every page locally.
Not done yet: restyling inner pages beyond the global shell, dark mode, notifications, charts/sparklines (no trend data exists).

## Phase 2
Approach: the shared component classes used by every template (panel, data-table, forms, buttons, badges, status pills,
filters, pagination, alerts, modal, auth, attendance widget) were restyled once in static/css/growwex.css, so all existing
pages (leads, lead detail/forms, contacts, segments, calling, attendance, holidays, staff, imports, analytics, reports,
audit log, settings, auth) share the Growwex look without markup or behaviour changes. Added the missing "processing" status colour.
Modules that do NOT exist in this repo (so nothing to redesign): WhatsApp inbox, Tasks, Calendar, AI assistant.
Verification: Django is not installable in the build sandbox, so `manage.py test` was NOT run. CSS was smoke-tested in Chromium
on hand-written sample markup only (desktop 1440px, mobile 390px: no horizontal overflow). Real pages were not rendered.

## Final package - verification status (honest)
Checks actually run (static only, no Django): baseline diff vs original (no file missing; only 6 files added, 62 modified),
py_compile on every .py (0 failures), every {% url %} name exists in crm/urls.py, template tag balance, every {% static %} and
include/extends target exists, CSS brace balance, Chromium smoke render of sample markup (1440/390px, no overflow).
NOT run: manage.py check / test, migrations check, real-browser testing of the running app, admin/staff flows.
Blocker: Django is not installed in the build sandbox and PyPI is unreachable (DNS failure), no wheel cache.
Also changed: DEFAULT_FROM_EMAIL display name -> "Growwex CRM" (address unchanged).

## Final verified package
Added scripts/verify_growwex.ps1 + .bat, scripts/static_checks.py, docs/FINAL_VERIFICATION_GUIDE.md. staticfiles/ (a collected copy
that ships in the original archive) was refreshed with growwex.css and static/img so it is not stale; collectstatic regenerates it on deploy.
The .ps1 itself was NOT executed (no PowerShell in the build sandbox).
