/* "Load more" for the lead / contact lists. Progressive enhancement of the normal pagination:
   - the Prev/Next links keep working without JavaScript and keep their URLs;
   - with JavaScript a button fetches the NEXT page's rows (same filters / sort / permissions, enforced by the server)
     and appends them to the table;
   - duplicates are impossible: every row carries data-id and a Set of ids already shown is checked before appending
     (new leads arriving between loads shift the offsets, so the same record could otherwise come back);
   - infinite scroll is deliberately NOT used: bulk actions, the footer and keyboard users need a stable end of list. */
(function () {
  'use strict';
  var wrap = document.querySelector('[data-load-more]');
  var table = document.querySelector('table.data-table[data-rows-table], table.lead-cards, table.contact-table');
  if (!wrap || !table || !window.fetch) return;
  var tbody = table.tBodies[0];
  var btn = wrap.querySelector('button');
  var status = wrap.querySelector('[data-load-more-status]');
  if (!tbody || !btn) return;

  var seen = new Set();
  Array.prototype.forEach.call(tbody.querySelectorAll('tr[data-id]'), function (tr) { seen.add(tr.getAttribute('data-id')); });
  var nextUrl = btn.getAttribute('data-url');
  var total = Number(btn.getAttribute('data-total')) || 0;
  var busy = false;

  wrap.hidden = false;                                   // only shown when JavaScript can drive it
  var pager = document.querySelector('.pagination .pages');

  function say(t) { if (status) status.textContent = t; }
  function range() { var r = document.querySelector('[data-range]'); if (r) r.textContent = '1\u2013' + seen.size; }

  function finish() {
    btn.hidden = true;
    say('All ' + (total || seen.size) + ' loaded.');
  }

  function more() {
    if (busy || !nextUrl) return;
    busy = true; btn.disabled = true; btn.setAttribute('aria-busy', 'true'); say('Loading\u2026');
    fetch(nextUrl, { credentials: 'same-origin', headers: { 'X-Requested-With': 'fetch' } })
      .then(function (r) {
        if (!r.ok) { var e = new Error('http'); e.status = r.status; throw e; }
        var next = r.headers.get('X-Next-Page-URL') || '';
        var t = Number(r.headers.get('X-Total-Count'));
        return r.text().then(function (html) { return { html: html, next: next, total: t }; });
      })
      .then(function (res) {
        var tpl = document.createElement('template');
        tpl.innerHTML = res.html;                         // <template> parses bare <tr> rows correctly
        var added = 0, frag = document.createDocumentFragment();
        Array.prototype.forEach.call(tpl.content.querySelectorAll('tr[data-id]'), function (tr) {
          var id = tr.getAttribute('data-id');
          if (seen.has(id)) return;                       // duplicate guard
          seen.add(id); frag.appendChild(tr); added++;
        });
        tbody.appendChild(frag);
        if (res.total) total = res.total;
        nextUrl = res.next;
        if (pager) pager.hidden = true;                   // the page links would now repeat rows already shown
        range();
        document.dispatchEvent(new CustomEvent('rows-appended', { detail: { table: table, added: added } }));
        if (!nextUrl) { finish(); }
        else { btn.hidden = false; btn.setAttribute('data-url', nextUrl); say(seen.size + ' of ' + total + ' loaded'); }
      })
      .catch(function (e) {
        say(e && e.status === 503 ? 'The server is busy. Try again in a moment.' : 'Could not load more. Check your connection and try again.');
        btn.hidden = false;
      })
      .then(function () { busy = false; btn.disabled = false; btn.removeAttribute('aria-busy'); });
  }

  btn.addEventListener('click', more);
})();
