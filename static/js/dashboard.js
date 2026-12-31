/* Dashboard charts. Data is rendered server-side into #dashboard-data; every number is real.
   Chart.js (~200 KB) is NOT in the page's script tags any more: it is fetched only when a chart canvas is within 300px of
   the viewport (IntersectionObserver). A page whose charts are never scrolled near, or that has no chart data, never
   downloads it. Failure shows a message + Retry; the trend table and source legend carry the same numbers. */
(function () {
  'use strict';
  var el = document.getElementById('dashboard-data');
  if (!el) return;
  var data;
  try { data = JSON.parse(el.textContent); } catch (e) { return; }

  var PALETTE = ['#1d6bf3', '#12b886', '#6b46db', '#e0a21b', '#1fa2c4', '#cf3a2b', '#8a96b8'];
  var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function fmtLabel(s, monthly) {
    var d = new Date(s + (monthly ? '-01' : '') + 'T00:00:00');
    if (isNaN(d)) return s;
    return monthly ? d.toLocaleDateString('en-IN', { month: 'short', year: '2-digit' })
                   : d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short' });
  }

  /* Trend table (always built, works without Chart.js) */
  var t = data.trend || {};
  var body = document.getElementById('trendTableBody');
  if (body && t.labels) {
    t.labels.forEach(function (l, i) {
      var tr = document.createElement('tr');
      var a = document.createElement('td'); a.textContent = fmtLabel(l, t.monthly);
      var b = document.createElement('td'); b.textContent = t.values[i];
      tr.appendChild(a); tr.appendChild(b); body.appendChild(tr);
    });
  }

  /* Legend swatches match the doughnut slices */
  var sw = document.querySelectorAll('#sourcesLegend .sw');
  Array.prototype.forEach.call(sw, function (n) { n.style.background = PALETTE[Number(n.dataset.i) % PALETTE.length]; });

  function init() {
    if (!window.Chart) return;
    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    Chart.defaults.color = '#5b6785';
    if (reduce) Chart.defaults.animation = false;

    var s = document.getElementById('sourcesChart');
    if (s && data.sources && data.sources.values.length) {
      new Chart(s, {
        type: 'doughnut',
        data: { labels: data.sources.labels, datasets: [{ data: data.sources.values, backgroundColor: PALETTE, borderColor: '#fff', borderWidth: 2 }] },
        options: { cutout: '70%', maintainAspectRatio: false, plugins: { legend: { display: false } } }
      });
    }

    var c = document.getElementById('trendChart');
    if (c && t.labels && t.labels.length) {
      var labels = t.labels.map(function (l) { return fmtLabel(l, t.monthly); });
      var sets = [{ label: 'New leads', data: t.values, borderColor: '#1d6bf3', backgroundColor: 'rgba(29,107,243,.10)', fill: true, tension: .3, pointRadius: t.values.length > 40 ? 0 : 3, borderWidth: 2 }];
      if (t.previous && t.previous.length === t.values.length && t.previous_total) {
        sets.push({ label: 'Previous period', data: t.previous, borderColor: '#8a96b8', borderDash: [5, 4], fill: false, tension: .3, pointRadius: 0, borderWidth: 2 });
      }
      new Chart(c, {
        type: 'line',
        data: { labels: labels, datasets: sets },
        options: {
          maintainAspectRatio: false, interaction: { mode: 'index', intersect: false },
          plugins: { legend: { display: sets.length > 1, position: 'bottom', labels: { usePointStyle: true, boxWidth: 8 } } },
          scales: { x: { grid: { display: false }, ticks: { maxTicksLimit: 8 } }, y: { beginAtZero: true, ticks: { precision: 0 }, grid: { color: '#eef1f7' } } }
        }
      });
    }
  }

  /* ---- lazy Chart.js ------------------------------------------------------------------------------------ */
  var loader = document.getElementById('chartLoader');
  var targets = ['trendChart', 'sourcesChart'].map(function (id) { return document.getElementById(id); }).filter(Boolean);
  if (!targets.length || !loader) return;            // empty state / nothing to draw: never download the library

  var libState = window.Chart ? 'ready' : 'idle', waiting = [];
  function boxes() { return targets.map(function (c) { return c.closest ? (c.closest('.chart-box') || c.parentNode) : c.parentNode; }); }
  function mark(state) { boxes().forEach(function (b) { if (b && b.setAttribute) b.setAttribute('data-chart-state', state); }); }
  function flush(ok) { var q = waiting; waiting = []; q.forEach(function (cb) { cb(ok); }); }

  function loadLib(cb) {
    if (window.Chart) { libState = 'ready'; return cb(true); }
    waiting.push(cb);
    if (libState === 'loading') return;
    libState = 'loading';
    var sc = document.createElement('script');
    sc.src = loader.getAttribute('data-src');
    sc.async = true;
    sc.onload = function () { libState = window.Chart ? 'ready' : 'failed'; flush(!!window.Chart); };
    sc.onerror = function () { libState = 'failed'; flush(false); };
    document.head.appendChild(sc);
  }

  function showError() {
    boxes().forEach(function (b) {
      if (!b || b.querySelector('.chart-error')) return;
      var box = document.createElement('div'); box.className = 'chart-error'; box.setAttribute('role', 'alert');
      var msg = document.createElement('span'); msg.textContent = 'The chart could not load. The table has the same numbers.';
      var btn = document.createElement('button'); btn.type = 'button'; btn.className = 'btn-secondary btn-sm'; btn.textContent = 'Retry';
      btn.addEventListener('click', function () {
        boxes().forEach(function (x) { var e = x && x.querySelector('.chart-error'); if (e) e.remove(); });
        libState = 'idle'; start();
      });
      box.appendChild(msg); box.appendChild(btn); b.appendChild(box);
    });
    mark('error');
  }

  function start() {
    mark('loading');
    loadLib(function (ok) {
      if (!ok) return showError();
      try { init(); mark('ready'); } catch (e) { showError(); }
    });
  }

  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (entries) {
      if (entries.some(function (e) { return e.isIntersecting; })) { io.disconnect(); start(); }
    }, { rootMargin: '300px 0px' });
    targets.forEach(function (t) { io.observe(t); });
  } else if (document.readyState === 'complete') { start(); } else { window.addEventListener('load', start); }
})();
