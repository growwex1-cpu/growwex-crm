/* Reports & Analytics charts. Data comes from the page's own JSON (#bi-data) and is refreshed from the JSON feed
   (#bi-config data-url) at most once a minute while the tab is visible, and only re-drawn when the data changed. */
(function () {
  'use strict';
  if (!window.Chart) return;
  var el = document.getElementById('bi-data');
  if (!el) return;
  var data = JSON.parse(el.textContent);
  var cfg = document.getElementById('bi-config').dataset;
  var css = getComputedStyle(document.documentElement);
  var INK = (css.getPropertyValue('--ink-900') || '#0b1f5c').trim(), MUTED = (css.getPropertyValue('--ink-500') || '#66728d').trim();
  var GRID = '#e4e8f0';
  var PAL = ['#1D6BF3', '#12A150', '#F2A516', '#7C4DDB', '#E5484D', '#0EA5C6', '#64748B', '#D6409F'];
  var STATUS = {new: '#1D6BF3', docs_pending: '#F2A516', docs_complete: '#0EA5C6', meeting_requested: '#7C4DDB', processing: '#4338CA', approved: '#12A150', rejected: '#E5484D'};
  Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
  Chart.defaults.font.size = 12;
  Chart.defaults.color = MUTED;
  Chart.defaults.animation = {duration: 250};
  var charts = {};
  var narrow = function () { return window.innerWidth < 640; };

  function wrap(l, n) { var out = [], cur = ''; String(l).split(' ').forEach(function (w) { if ((cur + ' ' + w).trim().length > n && cur) { out.push(cur); cur = w; } else { cur = (cur + ' ' + w).trim(); } }); if (cur) out.push(cur); return out.length > 1 ? out : out[0]; }
  function sum(a) { return (a || []).reduce(function (x, y) { return x + (y || 0); }, 0); }
  function pct(v, t) { return t ? (v * 100 / t).toFixed(1) + '%' : '—'; }
  function axes(extra) {
    return {x: Object.assign({grid: {display: false}, ticks: {maxRotation: 0, autoSkip: true, maxTicksLimit: narrow() ? 5 : 10}}, (extra || {}).x),
            y: Object.assign({beginAtZero: true, grid: {color: GRID}, ticks: {precision: 0}}, (extra || {}).y)};
  }
  function legend(pos) { return {position: pos || 'bottom', labels: {boxWidth: 10, boxHeight: 10, usePointStyle: true, padding: 14}}; }
  var base = function () { return {responsive: true, maintainAspectRatio: false, interaction: {mode: 'index', intersect: false}}; };

  var B = {
    status: function (d) {
      var rows = d.status.rows.filter(function (r) { return r.value > 0; });
      if (!rows.length) return null;
      var total = d.status.total;
      return {type: 'doughnut', data: {labels: rows.map(function (r) { return r.label; }), datasets: [{data: rows.map(function (r) { return r.value; }), backgroundColor: rows.map(function (r) { return STATUS[r.key]; }), borderWidth: 2, borderColor: '#fff'}]},
        options: Object.assign(base(), {cutout: '64%', interaction: {mode: 'nearest', intersect: true}, plugins: {legend: legend(narrow() ? 'bottom' : 'bottom'), tooltip: {callbacks: {label: function (c) { return ' ' + c.label + ': ' + c.parsed + ' leads (' + pct(c.parsed, total) + ')'; }}}}})};
    },
    trend: function (d) {
      var t = d.trend; if (!sum(t.values)) return null;
      var ds = [{label: 'Leads created', data: t.values, borderColor: PAL[0], backgroundColor: 'rgba(29,107,243,.08)', fill: true, tension: .3, cubicInterpolationMode: 'monotone', pointRadius: t.values.length > 40 ? 0 : 3, borderWidth: 2.5}];
      if (t.prev_values) ds.push({label: 'Previous period', data: t.prev_values, borderColor: '#9AA7C2', borderDash: [5, 4], fill: false, tension: .3, cubicInterpolationMode: 'monotone', pointRadius: 0, borderWidth: 2});
      return {type: 'line', data: {labels: t.labels, datasets: ds}, options: Object.assign(base(), {scales: axes(), plugins: {legend: legend(), tooltip: {callbacks: {label: function (c) { return ' ' + c.dataset.label + ': ' + c.parsed.y; }}}}})};
    },
    funnel: function (d) {
      var f = d.funnel; if (!f.total) return null;
      return {type: 'bar', data: {labels: f.stages.map(function (s) { return wrap(s.label, 16); }), datasets: [{data: f.stages.map(function (s) { return s.value; }), backgroundColor: PAL[0], borderRadius: 6, barThickness: narrow() ? 18 : 24}]},
        options: Object.assign(base(), {indexAxis: 'y', scales: {x: {beginAtZero: true, grid: {color: GRID}, ticks: {precision: 0}}, y: {grid: {display: false}}}, plugins: {legend: {display: false}, tooltip: {callbacks: {label: function (c) { return ' ' + c.parsed.x + ' leads (' + (f.stages[c.dataIndex].percent == null ? '—' : f.stages[c.dataIndex].percent + '%') + ' of created)'; }}}}})};
    },
    decision: function (d) {
      var a = d.approved_vs_rejected; if (!a.approved && !a.rejected) return null;
      return {type: 'doughnut', data: {labels: ['Approved', 'Rejected'], datasets: [{data: [a.approved, a.rejected], backgroundColor: [STATUS.approved, STATUS.rejected], borderWidth: 2, borderColor: '#fff'}]},
        options: Object.assign(base(), {cutout: '64%', interaction: {mode: 'nearest', intersect: true}, plugins: {legend: legend(), tooltip: {callbacks: {label: function (c) { return ' ' + c.label + ': ' + c.parsed + ' (' + pct(c.parsed, a.approved + a.rejected) + ' of decided)'; }}}}})};
    },
    transitions: function (d) {
      var r = d.transitions.rows.slice(0, 8); if (!r.length) return null;
      return {type: 'bar', data: {labels: r.map(function (x) { return [x.from + ' →', x.to]; }), datasets: [{data: r.map(function (x) { return x.count; }), backgroundColor: PAL[3], borderRadius: 6, barThickness: 14}]},
        options: Object.assign(base(), {indexAxis: 'y', scales: {x: {beginAtZero: true, grid: {color: GRID}, ticks: {precision: 0}}, y: {grid: {display: false}, ticks: {font: {size: 11}}}}, plugins: {legend: {display: false}, tooltip: {callbacks: {title: function (i) { return r[i[0].dataIndex].from + ' → ' + r[i[0].dataIndex].to; }, label: function (c) { return ' ' + c.parsed.x + ' changes'; }}}}})};
    },
    followups: function (d) {
      var f = d.followups; if (!(f.today + f.upcoming + f.overdue + f.completed)) return null;
      return {type: 'bar', data: {labels: ['Due today', 'Upcoming', 'Overdue', 'Completed (period)'], datasets: [{data: [f.today, f.upcoming, f.overdue, f.completed], backgroundColor: [PAL[2], PAL[0], PAL[4], PAL[1]], borderRadius: 6, maxBarThickness: 46}]},
        options: Object.assign(base(), {scales: axes({x: {ticks: {autoSkip: false, maxRotation: 0, callback: function (v) { var l = this.getLabelForValue(v); return narrow() && l.length > 10 ? l.split(' ')[0] : l; }}}}), plugins: {legend: {display: false}, tooltip: {callbacks: {label: function (c) { return ' ' + c.parsed.y + ' follow-ups'; }}}}})};
    },
    completion: function (d) {
      var t = d.followups.completion_trend; if (!sum(t.values)) return null;
      return {type: 'line', data: {labels: t.labels, datasets: [{label: 'Follow-ups completed', data: t.values, borderColor: PAL[1], backgroundColor: 'rgba(18,161,80,.1)', fill: true, tension: .3, cubicInterpolationMode: 'monotone', pointRadius: t.values.length > 40 ? 0 : 3, borderWidth: 2.5}]},
        options: Object.assign(base(), {scales: axes(), plugins: {legend: {display: false}}})};
    },
    staff: function (d) {
      var s = d.staff.filter(function (r) { return r.leads_assigned || r.contacted || r.approved || r.rejected; }); if (!s.length) return null;
      var ds = [['Assigned', 'leads_assigned', PAL[0]], ['Contacted', 'contacted', PAL[5]], ['Interested', 'interested', PAL[2]], ['Docs complete', 'docs_complete', PAL[3]], ['Processing', 'processing', '#4338CA'], ['Approved', 'approved', PAL[1]], ['Rejected', 'rejected', PAL[4]]];
      var horiz = narrow() && s.length > 2;
      if (horiz) return {_h: Math.max(300, s.length * (ds.length * 13 + 18) + 60), type: 'bar', data: {labels: s.map(function (r) { return wrap(r.name, 14); }), datasets: ds.map(function (x) { return {label: x[0], data: s.map(function (r) { return r[x[1]]; }), backgroundColor: x[2], borderRadius: 3, barThickness: 9}; })},
        options: Object.assign(base(), {indexAxis: 'y', scales: {x: {beginAtZero: true, grid: {color: GRID}, ticks: {precision: 0}}, y: {grid: {display: false}, ticks: {autoSkip: false}}}, plugins: {legend: legend()}})};
      return {type: 'bar', data: {labels: s.map(function (r) { return r.name; }), datasets: ds.map(function (x) { return {label: x[0], data: s.map(function (r) { return r[x[1]]; }), backgroundColor: x[2], borderRadius: 4, maxBarThickness: 22}; })},
        options: Object.assign(base(), {scales: axes({x: {ticks: {autoSkip: false, maxRotation: narrow() ? 60 : 0, minRotation: narrow() ? 45 : 0, callback: function (v) { var l = this.getLabelForValue(v); return l.length > 14 ? l.slice(0, 13) + '…' : l; }}}}), plugins: {legend: legend(), tooltip: {callbacks: {title: function (i) { return i[0].label; }}}}})};
    },
    staffFollow: function (d) {
      var s = d.staff.filter(function (r) { return r.fu_done || r.fu_overdue; }); if (!s.length) return null;
      return {type: 'bar', data: {labels: s.map(function (r) { return r.name; }), datasets: [{label: 'Completed', data: s.map(function (r) { return r.fu_done; }), backgroundColor: PAL[1], borderRadius: 4, maxBarThickness: 26}, {label: 'Overdue now', data: s.map(function (r) { return r.fu_overdue; }), backgroundColor: PAL[4], borderRadius: 4, maxBarThickness: 26}]},
        options: Object.assign(base(), {scales: axes({x: {ticks: {autoSkip: false, callback: function (v) { var l = this.getLabelForValue(v); return l.length > 12 ? l.slice(0, 11) + '…' : l; }}}}), plugins: {legend: legend()}})};
    },
    staffDecision: function (d) {
      var s = d.staff.filter(function (r) { return r.approved || r.rejected; }); if (!s.length) return null;
      return {type: 'bar', data: {labels: s.map(function (r) { return r.name; }), datasets: [{label: 'Approved', data: s.map(function (r) { return r.approved; }), backgroundColor: PAL[1], stack: 'x', borderRadius: 4, maxBarThickness: 26}, {label: 'Rejected', data: s.map(function (r) { return r.rejected; }), backgroundColor: PAL[4], stack: 'x', borderRadius: 4, maxBarThickness: 26}]},
        options: Object.assign(base(), {scales: (function () { var a = axes({x: {stacked: true, ticks: {autoSkip: false, callback: function (v) { var l = this.getLabelForValue(v); return l.length > 12 ? l.slice(0, 11) + '…' : l; }}}, y: {stacked: true}}); return a; })(), plugins: {legend: legend(), tooltip: {callbacks: {afterBody: function (i) { var r = s[i[0].dataIndex]; return r.approval_rate == null ? '' : 'Approval rate: ' + r.approval_rate + '%'; }}}}})};
    },
    staffCalls: function (d) {
      var s = d.staff.filter(function (r) { return r.calls_total; }); if (!s.length) return null;
      return {type: 'bar', data: {labels: s.map(function (r) { return r.name; }), datasets: [{label: 'Calls', data: s.map(function (r) { return r.calls_total; }), backgroundColor: PAL[0], borderRadius: 4, maxBarThickness: 26}, {label: 'Answered', data: s.map(function (r) { return r.calls_answered; }), backgroundColor: PAL[1], borderRadius: 4, maxBarThickness: 26}]},
        options: Object.assign(base(), {scales: axes({x: {ticks: {autoSkip: false, callback: function (v) { var l = this.getLabelForValue(v); return l.length > 12 ? l.slice(0, 11) + '…' : l; }}}}), plugins: {legend: legend()}})};
    },
    staffHours: function (d) {
      var s = d.staff.filter(function (r) { return r.att_hours; }); if (!s.length) return null;
      return {type: 'bar', data: {labels: s.map(function (r) { return r.name; }), datasets: [{label: 'Hours worked', data: s.map(function (r) { return r.att_hours; }), backgroundColor: PAL[3], borderRadius: 4, maxBarThickness: 30}]},
        options: Object.assign(base(), {scales: axes({x: {ticks: {autoSkip: false, callback: function (v) { var l = this.getLabelForValue(v); return l.length > 12 ? l.slice(0, 11) + '…' : l; }}}, y: {ticks: {precision: 1}}}), plugins: {legend: {display: false}, tooltip: {callbacks: {label: function (c) { return ' ' + c.parsed.y + ' h (' + (s[c.dataIndex].att_days) + ' days)'; }}}}})};
    },
    contacts: function (d) {
      var c = d.contacts, rows = c.statuses.filter(function (r) { return r.value > 0; }); if (!rows.length) return null;
      return {type: 'doughnut', data: {labels: rows.map(function (r) { return r.label; }), datasets: [{data: rows.map(function (r) { return r.value; }), backgroundColor: rows.map(function (r, i) { return PAL[i % PAL.length]; }), borderWidth: 2, borderColor: '#fff'}]},
        options: Object.assign(base(), {cutout: '60%', interaction: {mode: 'nearest', intersect: true}, plugins: {legend: legend(), tooltip: {callbacks: {label: function (x) { return ' ' + x.label + ': ' + x.parsed + ' (' + pct(x.parsed, c.total_period) + ')'; }}}}})};
    },
    contactTrend: function (d) {
      var c = d.contacts; if (!sum(c.created_trend.values) && !sum(c.converted_trend.values)) return null;
      return {type: 'line', data: {labels: c.created_trend.labels, datasets: [{label: 'Contacts added', data: c.created_trend.values, borderColor: PAL[0], tension: .3, cubicInterpolationMode: 'monotone', pointRadius: 2, borderWidth: 2.5}, {label: 'Converted to leads', data: c.converted_trend.values, borderColor: PAL[1], tension: .3, cubicInterpolationMode: 'monotone', pointRadius: 2, borderWidth: 2.5}]},
        options: Object.assign(base(), {scales: axes(), plugins: {legend: legend()}})};
    },
    approvals: function (d) {
      var a = d.transitions.approvals; if (!sum(a.approved) && !sum(a.rejected)) return null;
      return {type: 'bar', data: {labels: a.labels, datasets: [{label: 'Approved', data: a.approved, backgroundColor: PAL[1], borderRadius: 4, maxBarThickness: 22}, {label: 'Rejected', data: a.rejected, backgroundColor: PAL[4], borderRadius: 4, maxBarThickness: 22}]},
        options: Object.assign(base(), {scales: axes(), plugins: {legend: legend()}})};
    },
    activity: function (d) {
      var a = d.activity; if (!a.total) return null;
      return {type: 'line', data: {labels: a.labels, datasets: [{label: 'Logged actions', data: a.values, borderColor: PAL[6], backgroundColor: 'rgba(100,116,139,.1)', fill: true, tension: .3, cubicInterpolationMode: 'monotone', pointRadius: a.values.length > 40 ? 0 : 2, borderWidth: 2.5}]},
        options: Object.assign(base(), {scales: axes(), plugins: {legend: {display: false}}})};
    },
    conversion: function (d) {
      var c = d.conversion_trend; if (!sum(c.counts)) return null;
      return {type: 'line', data: {labels: c.labels, datasets: [{label: 'Approved share of leads created', data: c.values, borderColor: PAL[1], backgroundColor: 'rgba(18,161,80,.1)', fill: true, tension: .3, cubicInterpolationMode: 'monotone', spanGaps: false, pointRadius: 3, borderWidth: 2.5}]},
        options: Object.assign(base(), {scales: axes({y: {suggestedMax: 10, ticks: {callback: function (v) { return v + '%'; }}}}), plugins: {legend: {display: false}, tooltip: {callbacks: {label: function (x) { return x.parsed.y == null ? ' no leads' : ' ' + x.parsed.y + '% of ' + c.counts[x.dataIndex] + ' leads'; }}}}})};
    },
    statusTrend: function (d) {
      var s = d.status_trend; if (!s.series.length) return null;
      return {type: 'bar', data: {labels: s.labels, datasets: s.series.map(function (x) { return {label: x.label, data: x.values, backgroundColor: STATUS[x.key], stack: 's', maxBarThickness: 28}; })},
        options: Object.assign(base(), {scales: axes({x: {stacked: true}, y: {stacked: true}}), plugins: {legend: legend()}})};
    },
    staffTrend: function (d) {
      var t = d.staff_trend; if (!sum(t.leads_created) && !sum(t.fu_completed)) return null;
      return {type: 'line', data: {labels: t.labels, datasets: [{label: 'Leads created', data: t.leads_created, borderColor: PAL[0], tension: .3, cubicInterpolationMode: 'monotone', pointRadius: 2, borderWidth: 2.5}, {label: 'Follow-ups completed', data: t.fu_completed, borderColor: PAL[1], tension: .3, cubicInterpolationMode: 'monotone', pointRadius: 2, borderWidth: 2.5}]},
        options: Object.assign(base(), {scales: axes(), plugins: {legend: legend()}})};
    }
  };

  function sparks() {
    document.querySelectorAll('svg[data-spark]').forEach(function (svg) {
      var v = svg.dataset.spark.split(',').map(Number); if (v.length < 2 || !sum(v)) { svg.remove(); return; }
      var mx = Math.max.apply(null, v), pts = v.map(function (y, i) { return (i * 100 / (v.length - 1)).toFixed(1) + ',' + (26 - (mx ? y / mx : 0) * 24).toFixed(1); }).join(' ');
      svg.innerHTML = '<polyline fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke" points="' + pts + '"/>';
    });
  }

  function draw() {
    document.querySelectorAll('canvas[data-chart]').forEach(function (cv) {
      var name = cv.dataset.chart, card = cv.closest('.bi-card'), empty = card && card.querySelector('.bi-empty');
      if (charts[name]) { charts[name].destroy(); delete charts[name]; }
      var conf = B[name] ? B[name](data) : null;
      cv.parentNode.hidden = !conf; if (empty) empty.hidden = !!conf;
      cv.parentNode.style.height = conf && conf._h ? conf._h + 'px' : '';
      cv.parentNode.style.maxWidth = conf && conf.type === 'doughnut' ? '360px' : ''; cv.parentNode.style.margin = conf && conf.type === 'doughnut' ? '0 auto' : '';
      if (conf) { charts[name] = new Chart(cv, conf); cv.setAttribute('aria-label', (card.querySelector('h2') || {}).textContent + ' chart'); }
    });
    sparks();
  }
  function kpis() {
    (data.cards || []).forEach(function (c) {
      var n = document.querySelector('[data-kpi="' + c.key + '"] [data-kpi-value]'); if (n) n.textContent = c.value;
    });
    var tb = document.getElementById('biStatusRows');
    if (tb) tb.innerHTML = data.status.rows.map(function (r) { return '<tr><td>' + r.label + '</td><td>' + r.value + '</td><td>' + (r.percent == null ? '—' : r.percent + '%') + '</td></tr>'; }).join('');
    var u = document.getElementById('biUpdated'); if (u) u.textContent = data.generated_at;
  }

  draw();
  var resizeT; window.addEventListener('resize', function () { clearTimeout(resizeT); resizeT = setTimeout(draw, 200); });

  // near-real-time refresh: only while the tab is visible, once a minute, and only when the server data changed
  var every = Math.max(30, parseInt(cfg.refresh || '60', 10)) * 1000, busy = false;
  setInterval(function () {
    if (document.hidden || busy) return;
    busy = true;
    fetch(cfg.url + window.location.search, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d && JSON.stringify(d.kpis) + JSON.stringify(d.trend) + JSON.stringify(d.staff) + JSON.stringify(d.followups) !== JSON.stringify(data.kpis) + JSON.stringify(data.trend) + JSON.stringify(data.staff) + JSON.stringify(data.followups)) { data = d; kpis(); draw(); } })
      .catch(function () {}).then(function () { busy = false; });
  }, every);
})();
