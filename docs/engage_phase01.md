# Growwex Engage AI — Phase 01 implementation report (rev 2: module count corrected)

**Read this first: what was and was not verified.** This work was done in the claude.ai chat sandbox, not Claude Code.
That sandbox has no network and no Django, so **`manage.py check`, the existing 1,074 tests, the new `engage` tests and
the three MCP installs were NOT executed.** Layout QA in a real Chromium was done against a stand-in renderer
(see §6). Run the commands in §9 before deploying.

## 1. MCPs (shadcn/ui, 21st.dev, Framelink Figma): NOT installed, NOT verified
`.mcp.json` (already in the ZIP) declares all three; it was left untouched (no overwrite, no keys added). Official
install pages could not be fetched (no network), so the commands in it are unconfirmed against current docs.
You need: a 21st.dev Magic API key (`TWENTY_FIRST_API_KEY`) and a Figma token (`FIGMA_API_KEY`). In Claude Code:
`claude mcp list`, then `/mcp` and confirm each server is connected with tools listed. No design in this phase was
made from MCP output; shadcn/21st.dev were used only as design reference, hand-ported to CSS tokens.

## 2. Architecture decisions
- Django templates kept. No React. New additive app `engage` (no models, no tables).
- **Single-tenant limitation (unchanged):** the CRM has no organization/tenant model. Engage AI inherits this. No
  multi-tenant isolation exists or is claimed. Future phases that store customer conversations, credentials or
  campaigns must plan tenancy before adding data.
- Access: new catalogue permissions `engage_view` (open workspace) and `engage_manage` (settings, integrations,
  credentials; marked critical and management-level). **No role is granted either automatically**; admin-level roles
  hold them implicitly; any other role needs an admin to tick them on the Roles page. Views use the existing
  `permission_required` decorator (login, deactivated account/role sign-out, 403).
- **Attendance gate unchanged and not bypassed.** `AttendanceRequiredMiddleware` is not modified; Engage URLs are
  namespaced and are not on its allow-list, so staff without an active day are redirected exactly as in the CRM.
  Decision to confirm: the shell loads the same activity reporter (`staff_activity.js`), so time in Engage counts as
  CRM activity and does not trigger inactivity warnings. Remove the block in `base_engage.html` if you disagree.
- Dark theme is Engage-only (`engage.css` + `data-theme`, key `engage.theme`). `style.css` and CRM pages untouched.

## 3. Changed / added files
Modified (existing): `requirements.txt` (split glued line; nothing removed), `crm/permissions.py` (2 permissions,
1 module label, `engage_manage` in MANAGEMENT_CODES), `kota_money/settings.py` (app + NoIndex middleware),
`kota_money/urls.py` (robots, sitemap, `/engage/`), `templates/base.html` (Engage link shown only with
`engage_view`), `static/img/icons.svg` (added sun, moon, monitor).
Added: `crm/migrations/0027_engage_permissions.py` (AlterModelOptions on the unmanaged AccessControl; required or the
existing `makemigrations --check` tests fail; no table or data touched), `engage/` (apps, navigation, views, urls,
seo, tests), `templates/engage/**`, `templates/seo/meta.html`, `static/engage/css/engage.css`,
`static/engage/js/engage.js`, this document.
Dependencies: none added.

> Superseded in Phase 02 rev 2: the module list below was realigned; see `docs/engage_phase02.md` section 3.2.

## 4. Workspace shell
Routes: `/engage/` (overview), `/engage/design-system/`, `/engage/<slug>/` for the 17 planned modules.
**Module count (corrected from the earlier draft, which said 15):** `engage/navigation.py` registers 18 entries: Overview (available) plus 17 planned modules. Admins (`engage_manage`) see all 17; members with only `engage_view` see 15, because Settings and Integrations are admin-only. The "15" in the earlier report and in the QA screenshot came from the member view / a hard-coded QA value; the live overview computes the number from the registry. The design-system page is a route, not a navigation entry.
Every module is registered as PLANNED in `engage/navigation.py`; the sidebar shows a "Soon" tag and the page says
nothing works yet. Settings and Integrations are `engage_manage` only. Overview shows no invented numbers.
Switching workspaces is a normal link inside the same session (no logout). Note: the existing logo files read
"Growwex CRM", so Engage uses the brand mark plus a "Growwex" wordmark; brand assets were not edited.

## 5. Design system (`engage.css`, reference page at `/engage/design-system/`)
Tokens `--eg-*` (light and dark), Inter + Sora (self-hosted, same files as the CRM), flat buttons (no gradients),
components with `eg-` prefix: buttons, icon buttons, inputs, search, filter bar, dropdown menu, tabs, cards, KPI cards,
tables (become cards on phones using `data-label`), pagination, native `<dialog>` modal/drawer/confirm, toasts
(`window.egToast`), tooltips, badges, empty/error/skeleton states, breadcrumbs, page header. Partials in
`templates/engage/partials/`. Accessibility: skip link, visible focus, roles/ARIA on tabs and menus, native dialog
focus trap, reduced-motion support, 40px+ phone tap targets. Layouts: desktop sidebar, tablet 72px icon rail,
phone drawer plus bottom bar.

## 6. Responsive QA actually performed
Tool: Playwright + Chromium against Engage templates rendered by a throwaway Jinja2 converter (NOT Django).
Widths 320, 360, 375, 390, 430, 768, 820, 1024, 1280, 1366, 1440, 1920, light and dark, 3 pages each.
Results: no page-level horizontal overflow at any width; no console errors; after a fix, no tap target under 36px on
phones. Only flag: the visually hidden table header on the design page at 320px (clipped by design). Interactions
confirmed: phone drawer open/Esc/backdrop/More, theme toggle and persistence, modal open/Esc, tab arrow keys, toast,
skip-link first tab stop, reduced motion, tablet rail. Screenshots were inspected for 390 light, 1440 dark and the
phone drawer only. **Not done:** real Django-rendered pages, real data, Safari/Firefox, contrast tooling, Lighthouse.

## 7. SEO
`engage/seo.py`: private by default. `X-Robots-Tag: noindex, nofollow, noarchive` on every response not registered as
public; `/robots.txt` disallows everything except registered public pages; `/sitemap.xml` is a valid empty urlset
(no public marketing pages exist; login is deliberately not public). `build_meta()` plus `templates/seo/meta.html`
give title, description, canonical, Open Graph, Twitter and JSON-LD for future public pages (add a `PublicPage`).
Trade-off: robots.txt blocks crawling, so crawlers that obey it never see the header; the header is defence in depth.

## 8. Known limitations
Not run: Django checks, any tests, MCPs. Single-tenant. Phase 01 has no real Engage functionality by design.
The activity-reporter decision (§2) needs your confirmation. Existing CRM tests that count sidebar links for users
holding `engage_view` could in theory differ; none were run. `SECURE_SSL_REDIRECT`, missing HSTS/CSP and the other
audit findings were deliberately not changed. `staticfiles/` in the ZIP is a stale build artifact: run collectstatic.

## 9. Run before deploying
    pip install -r requirements.txt
    python manage.py check --settings=kota_money.settings_test
    python manage.py makemigrations --check --dry-run --settings=kota_money.settings_test
    python manage.py test --settings=kota_money.settings_test
    python manage.py test engage --settings=kota_money.settings_test
    python manage.py migrate && python manage.py collectstatic --noinput
Then, as admin, give a test role "Open the Engage AI workspace" and check `/engage/` as that user.
Deploy: existing build.sh is sufficient (migrate adds 0027, a metadata-only migration). Rollback: `migrate crm 0026`.
