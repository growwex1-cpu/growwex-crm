# Growwex CRM — UI/UX Redesign Report

Scope: visual/UX redesign of the Django CRM. No models, migrations, URLs, permissions or integrations were changed.
Branding is **Growwex** throughout (the internal Python package is still named `kota_money`; it is not user-visible).

## 1. What changed
- **Design system** (`static/css/style.css`): token-based (brand/ink/semantic colours, radii, shadows, spacing, type scale), solid flat buttons (no gradients), status pills, tables, forms, cards, empty states, focus rings, `prefers-reduced-motion` support. Self-hosted Inter + Sora fonts, Lucide icon sprite via `{% icon %}`.
- **App shell** (`templates/base.html`, `static/js/shell.js`): collapsible desktop sidebar, drawer ≤900px, bottom navigation ≤767px, topbar search (Ctrl/Cmd+K), user menu.
- **Branding**: new Growwex mark/lockups, favicon, apple-touch and 192/512 icons (`static/img/`), used in sidebar, collapsed rail, auth pages, mobile header, favicon.
- **Auth pages**: split layout (`auth_base.html`, `auth.css`).
- **Dashboard** (`templates/dashboard/dashboard.html`, `dashboard.css`, `dashboard.js`, `crm/dashboard_data.py`): KPI cards with sparkline and period delta, pipeline, lead-source doughnut, new-leads trend (vs previous period), follow-ups, recent leads, quick actions, insights, team performance (admin), activity, imports/transfers (admin). Period switch 7/30/90/365 days.
- **Other pages** pick up the new design system automatically (leads, contacts, calling, staff, attendance, imports, reports, settings, profile…). Table→card conversion on phones via the existing `responsive_tables.js`.
- Removed `mobile.css` and `growwex.css` (merged into `style.css`).

## 2. Dashboard data honesty
Only real data is shown. There is no revenue chart because no revenue data exists. "Loan value" is the `loan_amount` entered on leads and is labelled as such. Approval rate = approved ÷ all visible leads. Period figures count leads *created* in the period; follow-up counts are always "now". All queries go through `access.visible_leads(user)`, so staff only see their own data. Empty states are shown instead of zeros dressed up as charts.

## 3. Backend / security
Only `crm/views.py::dashboard()` changed (calls `dashboard_data`), plus a new `crm/templatetags/ui.py` and `crm/dashboard_data.py`. Aggregation uses a handful of grouped queries. No schema changes, CSRF and permission checks untouched.

## 4. MCP servers (project config: `.mcp.json`, no secrets stored)
| Server | Status |
|---|---|
| shadcn/ui MCP | Starts and answers the MCP handshake (7 tools listed). **Registry fetches were blocked** by this sandbox's network allowlist, so no component source could be pulled. |
| 21st.dev Magic | Config written. **Not verified** — needs your 21st.dev API key in `TWENTY_FIRST_API_KEY`. |
| Framelink Figma | Config written. **Not verified** — needs `FIGMA_API_KEY` (Figma personal access token) and a Figma file link; none was supplied. |

Because the project is Django templates, React/shadcn components were not pasted in; the design tokens and patterns were adapted to plain CSS. Existing user-level MCP configs were not touched. Never commit real keys; export them as environment variables.

## 5. Files
New: `static/css/dashboard.css`, `static/js/dashboard.js`, `static/js/shell.js`, `static/css/auth.css`, `static/img/*`, `static/fonts/*`, `static/vendor/chartjs/*`, `crm/dashboard_data.py`, `crm/templatetags/ui.py`, `.mcp.json`, this report.
Rewritten: `static/css/style.css`, `templates/base.html`, `templates/auth/auth_base.html`, `templates/dashboard/dashboard.html`, `templates/staff/staff_list.html` (button), `crm/views.py` (dashboard only).
Deleted: `static/css/mobile.css`, `static/css/growwex.css`.

## 6. Tests actually run
- `python manage.py check` → no issues.
- `scripts/static_checks.py` → PASS.
- Rendered with Playwright/Chromium against a seeded SQLite demo DB (70 leads, 4 users) at 1440/1024/768/390/320px: dashboard and All Leads — no horizontal overflow, no console errors. Other pages (contacts, calling, staff, imports, reports, settings, profile, segments, holidays, attendance) loaded at 1440 and 390 with HTTP 200 and no overflow or JS errors.
- Full Django test suite: see section 7.
- `node --check` on `dashboard.js`.

## 7. Full test result
`python manage.py test --settings=kota_money.settings_test` → **Ran 745 tests, OK** (the same 745 as the pre-redesign baseline; no regressions).

## 8. Limitations
- Not every secondary page was individually redesigned; many still carry legacy inline `style=` attributes (they render correctly with the new tokens, but are not yet cleaned up).
- Screenshots were taken with the demo data only; admin-only views were checked, staff-role and empty-database renders were not.
- Dark mode is not implemented.
- MCP: 21st.dev and Figma unverified (credentials needed); shadcn registry unreachable from this sandbox.
- Mobile real-device testing was not possible; verification used Chromium viewport emulation.
