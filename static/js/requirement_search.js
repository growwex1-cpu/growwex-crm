/* Requirement search scoring. Pure function, no DOM. MUST stay in sync with crm/catalog.py score_requirement()
   (scripts/test_requirement_search_parity.js runs the same fixtures through both and compares). */
(function (root) {
  function norm(t) { return String(t == null ? '' : t).normalize('NFKC').toLowerCase().split(/\s+/).filter(Boolean).join(' '); }
  function score(query, req) {
    var q = norm(query);
    if (!q) return 1;
    var name = norm(req.name), hi = norm(req.name_hi), cat = norm(req.category);
    var aliases = (req.aliases || []).filter(Boolean).map(norm);
    var hay = [name, hi, cat].concat(aliases).join(' ');
    var words = q.split(' ');
    for (var i = 0; i < words.length; i++) if (hay.indexOf(words[i]) === -1) return 0;
    var s = 10;
    if (name === q) s += 200;
    else if (name.indexOf(q) === 0) s += 120;
    else if (name.indexOf(q) !== -1) s += 80;
    else if (hi && hi.indexOf(q) !== -1) s += 70;
    else if (aliases.some(function (a) { return a.indexOf(q) !== -1; })) s += 50;
    else if (cat.indexOf(q) !== -1) s += 20;
    var nw = name.split(' ');
    if (words.every(function (w) { return nw.some(function (x) { return x.indexOf(w) === 0; }); })) s += 30;
    return s;
  }
  function search(query, reqs, limit) {
    var rows = [];
    reqs.forEach(function (r, i) { var sc = score(query, r); if (sc > 0) rows.push([sc, i, r]); });
    rows.sort(function (a, b) { return b[0] - a[0] || a[1] - b[1]; });
    return rows.slice(0, limit || 50).map(function (t) { return t[2]; });
  }
  var api = { norm: norm, score: score, search: search };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.GrowwexReqSearch = api;
})(typeof window !== 'undefined' ? window : globalThis);
