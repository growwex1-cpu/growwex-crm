#!/usr/bin/env node
/*
 * Executes static/js/{dashboard,lazy_widgets,load_more}.js in Node against a MINIMAL DOM stand-in (element tree, a CSS-subset
 * selector matcher, a controllable IntersectionObserver, fetch, <script> injection, CustomEvent).
 * This verifies the LOGIC (when things load, dedupe, retry, error states). It is NOT a browser: real rendering, timing and
 * network behaviour are verified by scripts/perf/browser_check.js (needs a browser).
 */
const fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert');
const SRC = (f) => fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'js', f), 'utf8');

/* ---------------- DOM stand-in ---------------- */
function parseSel(sel) {                                  // "a.b[x], c d" -> [[compound,...],...]
  return sel.split(',').map((s) => s.trim().split(/\s+/).map((c) => {
    const m = { tag: null, id: null, cls: [], attrs: [] };
    c.replace(/^([a-z0-9-]+)/i, (_, t) => { m.tag = t.toLowerCase(); return ''; });
    (c.match(/#[\w-]+|\.[\w-]+|\[[^\]]+\]/g) || []).forEach((p) => {
      if (p[0] === '#') m.id = p.slice(1); else if (p[0] === '.') m.cls.push(p.slice(1));
      else { const [k, v] = p.slice(1, -1).split('='); m.attrs.push([k, v === undefined ? null : v.replace(/["']/g, '')]); }
    });
    return m;
  }));
}
class El {
  constructor(tag) { this.tag = tag.toLowerCase(); this.attrs = {}; this.children = []; this.parent = null; this.handlers = {}; this._text = ''; this.hidden = false; this.disabled = false; this.className = ''; this.style = {}; }
  get classList() { const s = this; return { contains: (c) => s.className.split(/\s+/).includes(c), add: (c) => { if (!s.className.split(/\s+/).includes(c)) s.className = (s.className + ' ' + c).trim(); }, remove: (c) => { s.className = s.className.split(/\s+/).filter((x) => x && x !== c).join(' '); } }; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === 'class') this.className = String(v); if (k === 'id') this.id = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : (k === 'class' ? this.className || null : null); }
  removeAttribute(k) { delete this.attrs[k]; }
  hasAttribute(k) { return k in this.attrs; }
  set type(v) { this.attrs.type = v; } get type() { return this.attrs.type; }
  set src(v) { this.attrs.src = v; } get src() { return this.attrs.src; }
  set textContent(t) { this._text = String(t); this.children = []; } get textContent() { return this._text + this.children.map((c) => c.textContent).join(''); }
  set innerHTML(h) { this._html = h; this.children = []; if (this.tag === 'template') { this.content = new El('fragment'); (h.match(/<tr data-id="[^"]*"[^>]*>/g) || []).forEach((m) => { const tr = new El('tr'); tr.setAttribute('data-id', m.match(/data-id="([^"]*)"/)[1]); this.content.appendChild(tr); }); } }
  get innerHTML() { return this._html || ''; }
  appendChild(c) { if (c.tag === 'fragment') { c.children.slice().forEach((x) => this.appendChild(x)); c.children = []; return c; } if (c.parent) c.parent.children = c.parent.children.filter((x) => x !== c); c.parent = this; this.children.push(c); return c; }
  remove() { if (this.parent) { this.parent.children = this.parent.children.filter((x) => x !== this); this.parent = null; } }
  addEventListener(t, f) { (this.handlers[t] = this.handlers[t] || []).push(f); }
  dispatchEvent(e) { (this.handlers[e.type] || []).forEach((f) => f(e)); }
  click() { this.dispatchEvent({ type: 'click', target: this, preventDefault() {} }); }
  matchesCompound(m) { return (!m.tag || this.tag === m.tag) && (!m.id || this.id === m.id) && m.cls.every((c) => this.className.split(/\s+/).includes(c)) && m.attrs.every(([k, v]) => k in this.attrs && (v === null || this.attrs[k] === v)); }
  matchesChain(chain) { if (!this.matchesCompound(chain[chain.length - 1])) return false; let n = this.parent, i = chain.length - 2; while (i >= 0) { while (n && !n.matchesCompound(chain[i])) n = n.parent; if (!n) return false; n = n.parent; i--; } return true; }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  querySelectorAll(sel) { const alts = parseSel(sel); return this.all().filter((e) => alts.some((a) => e.matchesChain(a))); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  closest(sel) { const alts = parseSel(sel); let n = this; while (n) { if (alts.some((a) => n.matchesChain(a))) return n; n = n.parent; } return null; }
  get tBodies() { return this.querySelectorAll('tbody'); }
  scrollIntoView() {}
}
class IO { constructor(cb, opts) { this.cb = cb; this.opts = opts; this.targets = []; IO.last = this; } observe(t) { this.targets.push(t); } unobserve(t) { this.targets = this.targets.filter((x) => x !== t); } disconnect() { this.targets = []; this.disconnected = true; }
  fire(t, on = true) { this.cb([{ target: t, isIntersecting: on }]); } }
function world({ io = true, readyState = 'complete' } = {}) {
  const body = new El('body'), head = new El('head'), docListeners = {}, winListeners = {};
  const doc = { body, head, readyState, documentElement: new El('html'), scripts: [],
    getElementById: (id) => body.all().find((e) => e.id === id) || null,
    querySelector: (s) => body.querySelector(s), querySelectorAll: (s) => body.querySelectorAll(s),
    createElement: (t) => new El(t), createDocumentFragment: () => new El('fragment'),
    addEventListener: (t, f) => { (docListeners[t] = docListeners[t] || []).push(f); },
    dispatchEvent: (e) => { (docListeners[e.type] || []).forEach((f) => f(e)); } };
  head.appendChild = function (c) { El.prototype.appendChild.call(this, c); doc.scripts.push(c); return c; };
  const win = { document: doc, matchMedia: () => ({ matches: false }), addEventListener: (t, f) => { (winListeners[t] = winListeners[t] || []).push(f); },
    fireLoad: () => (winListeners.load || []).forEach((f) => f()), getComputedStyle: () => ({ fontFamily: 'Inter' }), CustomEvent: function (type, init) { this.type = type; this.detail = init && init.detail; } };
  if (io) win.IntersectionObserver = IO;
  return { body, head, doc, win, docListeners };
}
function run(file, w, extra = {}) {
  const ctx = { document: w.doc, window: w.win, CustomEvent: w.win.CustomEvent, IntersectionObserver: w.win.IntersectionObserver, getComputedStyle: w.win.getComputedStyle, console, Set, Promise, Number, Date, JSON, Math, Array, Object, String, isNaN, setTimeout, ...extra };
  if (extra.fetch) w.win.fetch = extra.fetch;            // real browsers expose fetch on window as well as globally
  ctx.window.Chart = extra.Chart; vm.runInNewContext(SRC(file), ctx);
  return ctx;
}
const tick = () => new Promise((r) => setTimeout(r, 0));
let pass = 0, fail = 0; const failures = [];
async function t(name, fn) { try { await fn(); pass++; console.log('  PASS  ' + name); } catch (e) { fail++; failures.push(name); console.log('  FAIL  ' + name + '\n        ' + (e && e.message)); } }
const add = (parent, tag, attrs = {}, id) => { const e = new El(tag); Object.entries(attrs).forEach(([k, v]) => e.setAttribute(k, v)); if (id) e.setAttribute('id', id); parent.appendChild(e); return e; };

(async () => {
  /* ======================= dashboard.js: lazy Chart.js ======================= */
  console.log('\n[dashboard.js] Chart.js loads only near the viewport');
  const dashDOM = (w, { canvases = true } = {}) => {
    const data = add(w.body, 'script', {}, 'dashboard-data');
    data.textContent = JSON.stringify({ trend: { labels: ['2026-11-01', '2026-11-02'], values: [3, 5], monthly: false, previous: [], previous_total: 0 }, sources: { labels: ['A', 'B'], values: [4, 4] } });
    add(w.body, 'span', { 'data-src': '/static/vendor/chartjs/chart.umd.js' }, 'chartLoader');
    if (canvases) { const box = add(w.body, 'div', { class: 'chart-box' }); add(box, 'canvas', {}, 'trendChart'); const box2 = add(w.body, 'div', { class: 'chart-box' }); add(box2, 'canvas', {}, 'sourcesChart'); }
  };
  const ChartStub = () => { const made = []; function Chart(el, cfg) { made.push({ el: el.id, type: cfg.type }); } Chart.defaults = { font: {}, color: '' }; Chart.made = made; return Chart; };
  await t('no chart canvases (empty state) -> the library is never requested', async () => { const w = world(); dashDOM(w, { canvases: false }); run('dashboard.js', w); assert.strictEqual(w.doc.scripts.length, 0); assert.strictEqual(IO.last && IO.last.targets.length || 0, 0); });
  await t('canvases present but not near the viewport -> NO script injected', async () => { const w = world(); dashDOM(w); run('dashboard.js', w); assert.strictEqual(w.doc.scripts.length, 0); assert.strictEqual(IO.last.targets.length, 2); assert.strictEqual(IO.last.opts.rootMargin, '300px 0px'); });
  await t('chart nears viewport -> one script injected with the configured src, then both charts drawn', async () => {
    const w = world(); dashDOM(w); const ctx = run('dashboard.js', w); const io = IO.last; io.fire(io.targets[0]);
    assert.strictEqual(w.doc.scripts.length, 1); assert.strictEqual(w.doc.scripts[0].src, '/static/vendor/chartjs/chart.umd.js');
    const C = ChartStub(); ctx.window.Chart = C; ctx.Chart = C; w.doc.scripts[0].onload();
    assert.deepStrictEqual(C.made.map((m) => m.el).sort(), ['sourcesChart', 'trendChart']); assert(w.body.querySelectorAll('.chart-box').every((b) => b.getAttribute('data-chart-state') === 'ready'));
  });
  await t('IntersectionObserver fires twice -> still only one script (observer disconnected)', async () => { const w = world(); dashDOM(w); run('dashboard.js', w); const io = IO.last; io.fire(io.targets[0]); assert(io.disconnected); assert.strictEqual(w.doc.scripts.length, 1); });
  await t('script fails -> error + Retry shown, table fallback unaffected; Retry loads again and succeeds', async () => {
    const w = world(); dashDOM(w); const ctx = run('dashboard.js', w); const io = IO.last; io.fire(io.targets[0]); w.doc.scripts[0].onerror();
    const errs = w.body.querySelectorAll('.chart-error'); assert.strictEqual(errs.length, 2); assert(w.body.querySelectorAll('.chart-box').every((b) => b.getAttribute('data-chart-state') === 'error'));
    errs[0].querySelector('button').click(); assert.strictEqual(w.doc.scripts.length, 2, 'retry injects a fresh script'); assert.strictEqual(w.body.querySelectorAll('.chart-error').length, 0);
    const C = ChartStub(); ctx.window.Chart = C; ctx.Chart = C; w.doc.scripts[1].onload(); assert.strictEqual(C.made.length, 2);
  });
  await t('library already on the page -> no extra download', async () => { const w = world(); dashDOM(w); const C = ChartStub(); const ctx = run('dashboard.js', w, { Chart: C }); ctx.Chart = C; const io = IO.last; io.fire(io.targets[0]); assert.strictEqual(w.doc.scripts.length, 0); assert.strictEqual(C.made.length, 2); });
  await t('no IntersectionObserver (old browser) -> loads after the load event instead', async () => { const w = world({ io: false, readyState: 'loading' }); dashDOM(w); run('dashboard.js', w); assert.strictEqual(w.doc.scripts.length, 0); w.win.fireLoad(); assert.strictEqual(w.doc.scripts.length, 1); });
  await t('trend table is still built without Chart.js', async () => { const w = world(); dashDOM(w); add(w.body, 'tbody', {}, 'trendTableBody'); run('dashboard.js', w); assert.strictEqual(w.doc.getElementById('trendTableBody').children.length, 2); });

  /* ======================= lazy_widgets.js ======================= */
  console.log('\n[lazy_widgets.js] cards fetched when near the viewport');
  const widgetWorld = (opts) => { const w = world(opts); const a = add(w.body, 'div', { 'data-widget-url': '/dashboard/widget/recent_imports/', 'data-widget-state': 'idle' }); return { w, a }; };
  const fetchSeq = (...resps) => { const calls = []; const f = (url, init) => { calls.push({ url, init }); const r = resps.shift(); return r instanceof Error ? Promise.reject(r) : Promise.resolve(r); }; f.calls = calls; return f; };
  const ok = (html) => ({ ok: true, status: 200, text: () => Promise.resolve(html), headers: { get: () => null } });
  const bad = (status) => ({ ok: false, status, text: () => Promise.resolve(''), headers: { get: () => null } });
  await t('nothing is fetched until the card nears the viewport (250px margin)', async () => { const { w } = widgetWorld(); const f = fetchSeq(); run('lazy_widgets.js', w, { fetch: f }); assert.strictEqual(f.calls.length, 0); assert.strictEqual(IO.last.opts.rootMargin, '250px 0px'); });
  await t('near viewport -> one same-origin fetch, HTML inserted, state ready, widget-loaded event, unobserved', async () => {
    const { w, a } = widgetWorld(); const f = fetchSeq(ok('<table class="data-table"></table>')); let evt = null; w.doc.addEventListener('widget-loaded', (e) => { evt = e; });
    run('lazy_widgets.js', w, { fetch: f }); IO.last.fire(a); IO.last.fire(a); await tick(); await tick();
    assert.strictEqual(f.calls.length, 1); assert.strictEqual(f.calls[0].init.credentials, 'same-origin'); assert.strictEqual(f.calls[0].init.headers['X-Requested-With'], 'fetch');
    assert.strictEqual(a.getAttribute('data-widget-state'), 'ready'); assert(a.innerHTML.includes('data-table')); assert(evt && evt.detail.node === a); assert.strictEqual(IO.last.targets.length, 0);
  });
  await t('503 -> "busy" message with Retry; Retry succeeds', async () => {
    const { w, a } = widgetWorld(); const f = fetchSeq(bad(503), ok('<p>ok</p>')); run('lazy_widgets.js', w, { fetch: f }); IO.last.fire(a); await tick(); await tick();
    assert.strictEqual(a.getAttribute('data-widget-state'), 'error'); assert(/busy/.test(a.textContent)); a.querySelector('button').click(); await tick(); await tick();
    assert.strictEqual(a.getAttribute('data-widget-state'), 'ready'); assert.strictEqual(f.calls.length, 2);
  });
  await t('403 -> access message, NO retry button (never hammer a forbidden endpoint)', async () => { const { w, a } = widgetWorld(); run('lazy_widgets.js', w, { fetch: fetchSeq(bad(403)) }); IO.last.fire(a); await tick(); await tick(); assert(/access/.test(a.textContent)); assert.strictEqual(a.querySelector('button'), null); });
  await t('network failure -> generic error + Retry', async () => { const { w, a } = widgetWorld(); run('lazy_widgets.js', w, { fetch: fetchSeq(new Error('net')) }); IO.last.fire(a); await tick(); await tick(); assert(/could not load/.test(a.textContent)); assert(a.querySelector('button')); });
  await t('no IntersectionObserver -> loads after the page load event', async () => { const { w, a } = widgetWorld({ io: false, readyState: 'loading' }); const f = fetchSeq(ok('x')); run('lazy_widgets.js', w, { fetch: f }); assert.strictEqual(f.calls.length, 0); w.win.fireLoad(); await tick(); await tick(); assert.strictEqual(f.calls.length, 1); });
  await t('page without widgets (non-admin) -> script does nothing', async () => { const w = world(); const f = fetchSeq(); run('lazy_widgets.js', w, { fetch: f }); assert.strictEqual(f.calls.length, 0); });

  /* ======================= load_more.js ======================= */
  console.log('\n[load_more.js] append next page, never duplicate');
  const listDOM = (w, ids, { total = 5, next = '?page=2&rows=1' } = {}) => {
    const table = add(w.body, 'table', { class: 'data-table lead-cards' }); const tbody = add(table, 'tbody'); ids.forEach((i) => add(tbody, 'tr', { 'data-id': i }));
    const pag = add(w.body, 'div', { class: 'pagination' }); add(pag, 'span', { 'data-range': '' }); add(pag, 'div', { class: 'pages' });
    const wrap = add(pag, 'div', { 'data-load-more': '' }); wrap.hidden = true; const btn = add(wrap, 'button', { 'data-url': next, 'data-total': total }); add(wrap, 'span', { 'data-load-more-status': '' });
    return { table, tbody, wrap, btn, pages: pag.querySelector('.pages') };
  };
  const rowsResp = (ids, next, total) => ({ ok: true, status: 200, headers: { get: (h) => (h === 'X-Next-Page-URL' ? next : h === 'X-Total-Count' ? String(total) : null) }, text: () => Promise.resolve(ids.map((i) => `<tr data-id="${i}"></tr>`).join('')) });
  await t('JavaScript on -> the button is revealed; page links stay for no-JS', async () => { const w = world(); const d = listDOM(w, ['1', '2']); run('load_more.js', w, { fetch: fetchSeq(), window: w.win }); assert.strictEqual(d.wrap.hidden, false); });
  await t('click -> fetch(next url) with fetch header; new rows appended; event + range + next url updated; pager hidden', async () => {
    const w = world(); const d = listDOM(w, ['1', '2']); const f = fetchSeq(rowsResp(['3', '4'], '?page=3&rows=1', 6)); let ev = null; w.doc.addEventListener('rows-appended', (e) => { ev = e; });
    run('load_more.js', w, { fetch: f }); d.btn.click(); await tick(); await tick(); await tick();
    assert.strictEqual(f.calls[0].url, '?page=2&rows=1'); assert.strictEqual(f.calls[0].init.headers['X-Requested-With'], 'fetch');
    assert.deepStrictEqual(d.tbody.children.map((r) => r.getAttribute('data-id')), ['1', '2', '3', '4']); assert.strictEqual(ev.detail.added, 2); assert(ev.detail.table === d.table);
    assert.strictEqual(d.btn.getAttribute('data-url'), '?page=3&rows=1'); assert.strictEqual(d.pages.hidden, true); assert.strictEqual(w.doc.querySelector('[data-range]').textContent, '1\u20134');
  });
  await t('DUPLICATES are skipped (a new lead shifted the offsets so id 2 comes back)', async () => {
    const w = world(); const d = listDOM(w, ['1', '2']); const f = fetchSeq(rowsResp(['2', '3'], '', 3)); run('load_more.js', w, { fetch: f }); d.btn.click(); await tick(); await tick(); await tick();
    assert.deepStrictEqual(d.tbody.children.map((r) => r.getAttribute('data-id')), ['1', '2', '3']);
  });
  await t('last page (empty next url) -> button hidden and "All N loaded"', async () => { const w = world(); const d = listDOM(w, ['1']); run('load_more.js', w, { fetch: fetchSeq(rowsResp(['2'], '', 2)) }); d.btn.click(); await tick(); await tick(); await tick(); assert.strictEqual(d.btn.hidden, true); assert(/All 2 loaded/.test(d.wrap.querySelector('[data-load-more-status]').textContent)); });
  await t('server busy (503) -> message, button stays usable, retry appends', async () => {
    const w = world(); const d = listDOM(w, ['1']); const f = fetchSeq(bad(503), rowsResp(['2'], '', 2)); run('load_more.js', w, { fetch: f }); d.btn.click(); await tick(); await tick(); await tick(); await tick();
    assert(/busy/.test(d.wrap.querySelector('[data-load-more-status]').textContent)); assert.strictEqual(d.btn.disabled, false); assert.strictEqual(d.btn.hidden, false); d.btn.click(); await tick(); await tick(); await tick(); assert.strictEqual(d.tbody.children.length, 2);
  });
  await t('double click while loading -> a single request', async () => { const w = world(); const d = listDOM(w, ['1']); const f = fetchSeq(rowsResp(['2'], '', 2), rowsResp(['9'], '', 2)); run('load_more.js', w, { fetch: f }); d.btn.click(); d.btn.click(); await tick(); await tick(); await tick(); assert.strictEqual(f.calls.length, 1); });
  await t('page without the markup (e.g. one page of results) -> no-op', async () => { const w = world(); add(w.body, 'table', { class: 'data-table lead-cards' }); const f = fetchSeq(); run('load_more.js', w, { fetch: f }); assert.strictEqual(f.calls.length, 0); });

  console.log(`\n${pass} passed, ${fail} failed`); if (fail) { console.log('FAILED: ' + failures.join('; ')); process.exit(1); }
})();
