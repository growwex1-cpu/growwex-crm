/* Below-the-fold dashboard cards. A placeholder `.widget-body[data-widget-url]` is fetched only when it comes within
   250px of the viewport (IntersectionObserver); without IntersectionObserver it loads after the page's load event.
   States (data-widget-state): idle > loading > ready | error. Error shows a message + Retry; a 503 (server shedding load)
   gets the "busy" wording. One request per widget, never repeated once ready. Content is server-rendered HTML for the
   admin's own session; the endpoint answers 403 to everyone else. */
(function () {
  'use strict';
  var nodes = Array.prototype.slice.call(document.querySelectorAll('[data-widget-url]'));
  if (!nodes.length) return;

  function setState(n, s) { n.setAttribute('data-widget-state', s); }

  function fail(n, status) {
    setState(n, 'error');
    n.textContent = '';
    var box = document.createElement('div'); box.className = 'widget-error'; box.setAttribute('role', 'alert');
    var msg = document.createElement('span');
    msg.textContent = status === 503 ? 'The server is busy right now.' : (status === 403 ? 'You do not have access to this card.' : 'This card could not load.');
    box.appendChild(msg);
    if (status !== 403) {
      var b = document.createElement('button'); b.type = 'button'; b.className = 'btn-secondary btn-sm'; b.textContent = 'Retry';
      b.addEventListener('click', function () { load(n); });
      box.appendChild(b);
    }
    n.appendChild(box);
  }

  function load(n) {
    if (n.getAttribute('data-widget-state') === 'loading' || n.getAttribute('data-widget-state') === 'ready') return;
    setState(n, 'loading');
    n.setAttribute('aria-busy', 'true');
    fetch(n.getAttribute('data-widget-url'), { credentials: 'same-origin', headers: { 'X-Requested-With': 'fetch' } })
      .then(function (r) {
        if (!r.ok) { var e = new Error('http'); e.status = r.status; throw e; }
        return r.text();
      })
      .then(function (html) {
        n.innerHTML = html;               // trusted: same-origin, server-rendered, auto-escaped template
        setState(n, 'ready');
        n.removeAttribute('aria-busy');
        document.dispatchEvent(new CustomEvent('widget-loaded', { detail: { node: n } }));
      })
      .catch(function (e) { n.removeAttribute('aria-busy'); fail(n, e && e.status); });
  }

  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) { if (en.isIntersecting) { io.unobserve(en.target); load(en.target); } });
    }, { rootMargin: '250px 0px' });
    nodes.forEach(function (n) { io.observe(n); });
  } else {
    var all = function () { nodes.forEach(load); };
    if (document.readyState === 'complete') all(); else window.addEventListener('load', all);
  }
})();
