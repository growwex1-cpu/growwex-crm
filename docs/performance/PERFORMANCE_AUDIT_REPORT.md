# Growwex CRM v3 - performance audit and implementation report

## 0. Read this first
**No performance improvement is claimed as measured.** This build environment has no Django, no browser, no Redis, no
database and no network, so nothing here was timed, rendered or load-tested. What was executed: static checks, the
JavaScript logic against a DOM stand-in, and exact byte counts of the shipped files. Everything else is marked
IMPLEMENTED - NOT RUNTIME-VERIFIED and comes with a ready-to-run script that produces the real numbers (section 6).

## 1. What already existed in v2 (audited, left as is)
| Area | Already in v2 |
|---|---|
| Images | Every `<img>` has width/height (no layout shift); all are small SVG brand marks; Inter font preloaded, `font-display: swap` |
| Scripts | All `defer`; per-page `extra_scripts`; Chart.js and `dashboard.js` only on the dashboard; `bi.js` only on BI pages |
| Dashboard | One conditional-aggregate query for KPI counts, one query each for pipeline / trend / sources; charts deferred to `window.load`; trend table works without Chart.js |
| Detail pages | `lazy_panels.js` loads secondary panels on demand |
| Pagination | Server-side `Paginator`, page size clamped to <= 200, `select_related` on list rows, document progress fetched in one query per page |
| Cache | `cache_utils` (fail-safe, per-user keys, stampede lock, generation "bump"), `post_save/delete` signals invalidate report caches on Lead / Contact / Assignment / Document / Staff / Activity / Call / Attendance; bulk jobs and imports invalidate explicitly. Deliberately never caches lead rows, statuses, assignments or permissions |
| Indexes | Reporting indexes (migration 0026) + assignee/phone and others on Lead |
| Monitoring / ops | `crm/ops`: request latency, DB latency, memory/disk, sampling, a route-class load shedder, an allow-listed self-expiring mitigation. AI is advisory only; nothing it says is executed |

## 2. Newly implemented
| # | Item | Status |
|---|---|---|
| 1 | Logos: `loading="eager" fetchpriority="high" decoding="async"` (sidebar logo, auth logos); sidebar collapsed-state mark `loading="lazy"` (hidden by default); topbar mark eager. **No below-the-fold `<img>` exists in the app, so there was nothing else to lazy-load.** | Attributes checked in templates; browser behaviour NOT RUNTIME-VERIFIED |
| 2 | Chart.js (205,615 B / 69,726 B gzip) is no longer a page script. `dashboard.js` injects it when a chart canvas is within 300 px of the viewport; skeleton while loading, error + Retry on failure, table fallback; never loaded when there is no chart data | Logic executed (Node, 8 checks). Real timing NOT VERIFIED |
| 3 | Admin cards "Recent imports" / "Recent transfers": placeholders + `lazy_widgets.js` fetch `dashboard/widget/<name>/` when within 250 px; skeleton, 403/503/network error states, Retry; the two queries no longer run at page load; endpoint is admin-only, `private, no-store`, classed BACKGROUND (sheddable) in ops | JS logic executed (7 checks). Server side: Django tests written, NOT executed |
| 4 | "Load more" for All Leads, My Leads, Contacts: same URL/filters/sort/permissions, fetches only `<tr>` rows, de-duplicates by `data-id`, out-of-range page returns no rows, Prev/Next links remain the no-JS fallback; bulk-select, confirm-delete and mobile card layout work for appended rows. **Infinite scroll deliberately not used** (bulk actions and a stable list end matter more here) | JS logic executed (7 checks). Server side NOT executed |
| 5 | Contact lists now have a unique tie-breaker (`-id`): ordering by a non-unique column could repeat or skip records across pages (an existing correctness bug that "Load more" would have exposed) | Code reviewed; test written, NOT executed |
| 6 | Lead list pages no longer load `extra_data`, `n8n_error`, `n8n_payload_hash` (unused by the list) | NOT RUNTIME-VERIFIED |
| 7 | Cache: optional shared Redis via `REDIS_URL` (Django's built-in backend, short timeouts, key prefix); `bump()` is now an atomic `INCR` so one write invalidates all workers when Redis is used; "Source" dropdown caches now invalidate on lead/contact create, edit, delete and on bulk jobs/imports (previously stale for up to 5 minutes) | NOT RUNTIME-VERIFIED (no Redis) |
| 8 | Mobile: skeletons and reserved heights (no layout shift when cards fill in), `content-visibility:auto` on the below-the-fold dashboard band, Inter fallback font scaled to Inter's metrics, inputs 16 px | NOT RUNTIME-VERIFIED |
| 9 | Tooling: `manage.py perf_audit` (query count / DB time / size / N+1 suspects per page, read-only), `scripts/perf/loadtest.py` (concurrent users), `scripts/perf/browser_check.js` (Playwright: low-end Android emulation, verifies the lazy-loading claims from real network logs, CLS, LCP) | Written; NOT RUN |

## 3. Defect found in the previous upgrade (fixed here)
Thirteen routes added by the requirements/credentials/automation upgrade were not classified in `crm/ops/workload.py`.
The repository's own test `test_every_route_is_classified` would have failed. They are now classified (and so is the new
`dashboard_widget`); `scripts/static_consistency_check.py` now enforces the same rule offline.

## 4. Deliberately NOT done (and why)
* **New indexes:** none added without `EXPLAIN` evidence on production-size data. `perf_audit --explain` gives that evidence.
* **`.only()` on list rows / more `defer`:** a missed field silently becomes one query per row; not worth the risk untested.
* **Deferring the other dashboard sections:** they sit near the top and already share one aggregate; extra round trips would slow the first screen.
* **Redis for background coordination:** jobs and the sync queue are database-backed with row locks; replacing them needs a new worker tier (infrastructure change). Redis is used for the cache only.
* **Cross-organization isolation:** this CRM is single-tenant (no organization dimension). Cache keys are per user and include every filter parameter; there is nothing to leak between organizations.
* **Ops architecture:** unchanged apart from route classification. No new automated action was added; the AI adapter remains advisory.

## 5. Before / after
### 5.1 Measured here: shipped JavaScript on the dashboard (exact bytes of the real files)
| | Before (v2) | After | Change |
|---|---|---|---|
| Script tags on first load (base + dashboard) | 224,223 B raw / 77,017 B gzip | 25,042 B raw / 9,721 B gzip | -199,181 B raw / -67,296 B gzip |
Applies when the chart is not within 300 px of the first screen (typical on a phone). If the chart is already in view the
same Chart.js is still fetched, but after `dashboard.js` runs rather than when the HTML is parsed, which can make the chart
appear slightly LATER on fast desktops. `browser_check.js` measures this trade-off; if it hurts, raise the observer margin.
`upgrade.css` (7.9 KB / 2.8 KB gzip) is loaded on every page; `load_more.js` (1.6 KB gzip) only on the three lists.

### 5.2 By construction, NOT measured
* Admin dashboard: 2 fewer queries at load (moved to the widget request).
* Lead/contact "Load more": the response is rows only (no filters, staff list, stats, document-type queries).

### 5.3 Page load time, query counts, API latency, memory, concurrency
**NOT MEASURED.** Run section 6 on a staging copy, on v2 and on v3, and fill in the table from the output.

## 6. How to get the real before/after numbers (staging copy, never production)
```
python manage.py perf_audit --user <admin> --runs 7 --explain --json before_or_after.json
GC_USER=<loadtest account> GC_PASS=... python3 scripts/perf/loadtest.py --base https://staging... --users 10 --duration 60 --i-am-not-testing-production
BASE=https://staging... GC_USER=... GC_PASS=... node scripts/perf/browser_check.js     # needs: npm i -D playwright && npx playwright install chromium
```
Server-side memory and latency over the load test: the existing ops dashboard (`/ops/`).

## 7. Verification status
See `results/` for raw output.
| Check | Result |
|---|---|
| Python compile (191 files), undefined-name scan, JS syntax (12 files), template block balance | PASSED (executed) |
| Static consistency incl. route-classification tripwire, migration chain, permissions | PASSED (executed) |
| Front-end logic of the three new scripts (22 checks, DOM stand-in) | PASSED (executed) - not a browser |
| Standalone Python (37), search parity, n8n workflows (59), Apps Script (15 + original) | PASSED (executed), unchanged by this phase |
| 126 Django tests (this phase's + upgrade suites), existing regression suite, migrations | NOT EXECUTED - Django unavailable |
| Real lazy-loading behaviour, layout shift, LCP, mobile smoothness | NOT TESTED - no browser |
| Query counts, page times, load test, memory, Redis behaviour | NOT TESTED |
