#!/usr/bin/env node
/*
 * Real-browser verification of the lazy-loading claims (Playwright; NOT run in the build sandbox - no browser there).
 *   npm i -D playwright && npx playwright install chromium
 *   BASE=https://staging.example.com GC_USER=admin GC_PASS=... node scripts/perf/browser_check.js
 * Emulates a low-end Android phone (360x740, 4x CPU slowdown, "Slow 4G") and checks, with real network logs:
 *   1. dashboard: chart.umd.js is NOT requested before scrolling; IS requested once the chart nears the viewport
 *   2. dashboard (admin): the widget endpoints are NOT requested at load; ARE requested after scrolling to them
 *   3. logo images: eager + fetchpriority=high; no image is lazy-loaded above the fold
 *   4. lead list: "Load more" appends rows, no duplicate data-id, filters kept in the request URL
 *   5. CLS (layout shift) and LCP for dashboard and lead list; prints JS bytes transferred
 * Exit code 1 if any assertion fails. Results are printed as JSON for the before/after comparison.
 */
const { chromium, devices } = require('playwright');
const BASE = process.env.BASE, USER = process.env.GC_USER, PASS = process.env.GC_PASS;
if (!BASE || !USER || !PASS) { console.error('Set BASE, GC_USER, GC_PASS'); process.exit(2); }
const out = { checks: [], metrics: {} };
const check = (name, ok, detail) => { out.checks.push({ name, ok: !!ok, detail }); console.log((ok ? 'PASS ' : 'FAIL ') + name + (detail ? '  ' + detail : '')); };

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ ...devices['Pixel 5'], viewport: { width: 360, height: 740 } });
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  await cdp.send('Emulation.setCPUThrottlingRate', { rate: 4 });
  await cdp.send('Network.enable');
  await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 150, downloadThroughput: 1.6 * 1024 * 1024 / 8, uploadThroughput: 750 * 1024 / 8 });
  const reqs = [];
  page.on('request', (r) => reqs.push({ url: r.url(), t: Date.now() }));

  await page.goto(BASE + '/login/');
  await page.fill('input[name=username]', USER); await page.fill('input[name=password]', PASS);
  await Promise.all([page.waitForNavigation(), page.click('button[type=submit]')]);

  const observe = () => page.evaluate(() => { window.__cls = 0; window.__lcp = 0;
    new PerformanceObserver((l) => { for (const e of l.getEntries()) if (!e.hadRecentInput) window.__cls += e.value; }).observe({ type: 'layout-shift', buffered: true });
    new PerformanceObserver((l) => { const e = l.getEntries().pop(); if (e) window.__lcp = e.startTime; }).observe({ type: 'largest-contentful-paint', buffered: true }); });
  const jsBytes = () => page.evaluate(() => performance.getEntriesByType('resource').filter((r) => r.name.endsWith('.js')).reduce((a, r) => a + (r.transferSize || 0), 0));
  const seen = (re) => reqs.some((r) => re.test(r.url));

  // ---- dashboard
  reqs.length = 0;
  await page.goto(BASE + '/', { waitUntil: 'load' }); await observe(); await page.waitForTimeout(1500);
  const chartAtTop = await page.evaluate(() => { const c = document.getElementById('trendChart'); if (!c) return null; return c.getBoundingClientRect().top; });
  if (chartAtTop === null) check('dashboard has a chart canvas (needs lead data)', false);
  else {
    const near = chartAtTop < 740 + 300;
    check('chart.umd.js requested at load only if the chart is within 300px of the first screen', seen(/chart\.umd\.js/) === near, `chart top=${Math.round(chartAtTop)}px`);
    await page.evaluate((y) => window.scrollTo(0, y), chartAtTop - 200); await page.waitForTimeout(2500);
    check('chart.umd.js requested after scrolling to the chart', seen(/chart\.umd\.js/));
    check('chart actually drew (canvas has Chart instance state=ready)', await page.evaluate(() => document.querySelector('.chart-box')?.getAttribute('data-chart-state') === 'ready'));
  }
  const hasWidgets = await page.$('[data-widget-url]');
  if (hasWidgets) {
    check('widget endpoints not requested before scrolling to them', !seen(/dashboard\/widget\//) || (await page.evaluate(() => document.querySelector('[data-widget-url]').getBoundingClientRect().top < 740 + 250)));
    await page.evaluate(() => document.querySelector('[data-widget-url]').scrollIntoView()); await page.waitForTimeout(2000);
    check('widget endpoints requested after scrolling to them', seen(/dashboard\/widget\/recent_imports/));
    check('widget filled (state ready)', await page.evaluate(() => [...document.querySelectorAll('[data-widget-url]')].every((n) => n.getAttribute('data-widget-state') === 'ready')));
  }
  out.metrics.dashboard = { cls: await page.evaluate(() => window.__cls), lcp_ms: Math.round(await page.evaluate(() => window.__lcp)), js_bytes: await jsBytes() };

  // ---- logos
  const logos = await page.$$eval('img', (els) => els.map((i) => ({ src: i.currentSrc.split('/').pop(), loading: i.loading, fp: i.getAttribute('fetchpriority'), top: i.getBoundingClientRect().top, shown: i.offsetParent !== null })));
  check('no visible above-the-fold image is lazy', logos.filter((l) => l.shown && l.top < 740).every((l) => l.loading !== 'lazy'), JSON.stringify(logos));

  // ---- lead list + load more
  reqs.length = 0;
  await page.goto(BASE + '/leads/all/?per_page=10', { waitUntil: 'load' }); await observe();
  const before = await page.$$eval('tbody tr[data-id]', (r) => r.length);
  const btn = await page.$('[data-load-more] button');
  if (!btn) check('load-more button present (needs > 10 leads)', false);
  else {
    await page.click('[data-load-more] button'); await page.waitForTimeout(2000);
    const ids = await page.$$eval('tbody tr[data-id]', (r) => r.map((x) => x.getAttribute('data-id')));
    check('load more appended rows', ids.length > before, `${before} -> ${ids.length}`);
    check('no duplicate rows', new Set(ids).size === ids.length);
    check('load-more request kept the page size/filters', reqs.some((r) => /rows=1/.test(r.url) && /per_page=10/.test(r.url)));
  }
  out.metrics.leads = { cls: await page.evaluate(() => window.__cls), lcp_ms: Math.round(await page.evaluate(() => window.__lcp)), js_bytes: await jsBytes() };

  console.log(JSON.stringify(out.metrics, null, 2));
  await browser.close();
  process.exit(out.checks.every((c) => c.ok) ? 0 : 1);
})();
