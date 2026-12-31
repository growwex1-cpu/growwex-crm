/* Growwex Engage AI shell behaviour (vanilla JS, ~4 KB, no dependencies).
 * Theme (light / dark / system, Engage only), mobile drawer, dropdown menus, tabs, native <dialog> modals and
 * drawers, toasts. Everything degrades gracefully: without JS the sidebar is visible and links still work.
 * Browser storage can be blocked, so every access is wrapped. */
(function () {
  'use strict';
  var root = document.documentElement;
  var $ = function (s, c) { return (c || document).querySelector(s); };
  var $$ = function (s, c) { return Array.prototype.slice.call((c || document).querySelectorAll(s)); };
  function store(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } }
  function read(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }

  /* ---- Theme: the inline <head> script already applied it before first paint; this wires the controls ---- */
  var mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  function applyTheme(mode) {
    var dark = mode === 'dark' || (mode !== 'light' && mq && mq.matches);
    if (dark) root.setAttribute('data-theme', 'dark'); else root.removeAttribute('data-theme');
    $$('[data-eg-theme]').forEach(function (b) { b.setAttribute('aria-current', b.getAttribute('data-eg-theme') === mode ? 'true' : 'false'); });
  }
  var mode = read('engage.theme') || 'system';
  applyTheme(mode);
  $$('[data-eg-theme]').forEach(function (b) {
    b.addEventListener('click', function () { mode = b.getAttribute('data-eg-theme'); store('engage.theme', mode); applyTheme(mode); closeMenus(); });
  });
  if (mq && mq.addEventListener) mq.addEventListener('change', function () { if ((read('engage.theme') || 'system') === 'system') applyTheme('system'); });

  /* ---- Mobile drawer ---- */
  var sidebar = $('#egSidebar'), backdrop = $('#egBackdrop'), menuBtn = $('#egMenuBtn'), moreBtn = $('#egMore');
  var lastFocus = null;
  function setDrawer(open) {
    if (!sidebar) return;
    sidebar.classList.toggle('is-open', open);
    if (backdrop) backdrop.classList.toggle('is-open', open);
    if (menuBtn) menuBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    document.body.style.overflow = open ? 'hidden' : '';
    if (open) { lastFocus = document.activeElement; var a = $('a', sidebar); if (a) a.focus(); }
    else if (lastFocus && lastFocus.focus) { lastFocus.focus(); lastFocus = null; }
  }
  if (menuBtn) menuBtn.addEventListener('click', function () { setDrawer(!sidebar.classList.contains('is-open')); });
  if (moreBtn) moreBtn.addEventListener('click', function () { setDrawer(true); });
  if (backdrop) backdrop.addEventListener('click', function () { setDrawer(false); });
  if (sidebar) sidebar.addEventListener('click', function (e) { var l = e.target.closest && e.target.closest('a[href]'); if (l && window.innerWidth < 768) setDrawer(false); });
  window.addEventListener('resize', function () { if (window.innerWidth >= 768 && sidebar && sidebar.classList.contains('is-open')) setDrawer(false); });

  /* ---- Dropdown menus ---- */
  function closeMenus(except) {
    $$('[data-eg-menu]').forEach(function (m) {
      if (m === except) return;
      var list = $('.eg-menu-list', m), btn = $('[aria-haspopup]', m);
      if (list && !list.hidden) { list.hidden = true; if (btn) btn.setAttribute('aria-expanded', 'false'); }
    });
  }
  $$('[data-eg-menu]').forEach(function (m) {
    var btn = $('[aria-haspopup]', m), list = $('.eg-menu-list', m);
    if (!btn || !list) return;
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      var open = list.hidden; closeMenus(m);
      list.hidden = !open; btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (open) { var first = $('a, button', list); if (first) first.focus(); }
    });
    list.addEventListener('keydown', function (e) {
      var items = $$('a, button', list), i = items.indexOf(document.activeElement);
      if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length].focus(); }
      if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
      if (e.key === 'Escape') { closeMenus(); btn.focus(); }
    });
  });
  document.addEventListener('click', function (e) { if (!e.target.closest || !e.target.closest('[data-eg-menu]')) closeMenus(); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') { closeMenus(); setDrawer(false); } });

  /* ---- Tabs (WAI-ARIA: arrow keys, Home, End) ---- */
  $$('[data-eg-tabs]').forEach(function (t) {
    var tabs = $$('[role="tab"]', t);
    function select(tab, focus) {
      tabs.forEach(function (x) {
        var on = x === tab;
        x.setAttribute('aria-selected', on ? 'true' : 'false'); x.tabIndex = on ? 0 : -1;
        var p = document.getElementById(x.getAttribute('aria-controls')); if (p) p.hidden = !on;
      });
      if (focus) tab.focus();
    }
    tabs.forEach(function (x, i) {
      x.addEventListener('click', function () { select(x); });
      x.addEventListener('keydown', function (e) {
        var n = null;
        if (e.key === 'ArrowRight') n = tabs[(i + 1) % tabs.length];
        if (e.key === 'ArrowLeft') n = tabs[(i - 1 + tabs.length) % tabs.length];
        if (e.key === 'Home') n = tabs[0];
        if (e.key === 'End') n = tabs[tabs.length - 1];
        if (n) { e.preventDefault(); select(n, true); }
      });
    });
  });

  /* ---- Dialogs and drawers (native <dialog>: focus trap, Esc and inert background come from the browser) ---- */
  document.addEventListener('click', function (e) {
    var o = e.target.closest && e.target.closest('[data-eg-open]');
    if (o) {
      var d = document.getElementById(o.getAttribute('data-eg-open'));
      if (d) { if (d.showModal) d.showModal(); else d.setAttribute('open', ''); }
      return;
    }
    var c = e.target.closest && e.target.closest('[data-eg-close]');
    if (c) { var dd = c.closest('dialog'); if (dd) { if (dd.close) dd.close(); else dd.removeAttribute('open'); } return; }
    if (e.target.tagName === 'DIALOG' && e.target.classList.contains('eg-dialog')) e.target.close();  // backdrop click
  });

  /* ---- Toasts ---- */
  var toasts = $('#egToasts');
  window.egToast = function (message, kind, ms) {
    if (!toasts) return;
    var t = document.createElement('div');
    t.className = 'eg-toast eg-toast-' + (kind || 'info');
    var p = document.createElement('p'); p.textContent = message; p.style.flex = '1';
    var b = document.createElement('button'); b.type = 'button'; b.className = 'eg-icon-btn'; b.setAttribute('aria-label', 'Dismiss notification');
    b.style.cssText = 'width:28px;height:28px;margin:-4px -6px 0 0'; b.textContent = '\u00d7';
    b.addEventListener('click', function () { t.remove(); });
    t.appendChild(p); t.appendChild(b); toasts.appendChild(t);
    setTimeout(function () { if (t.parentNode) t.remove(); }, ms || 5000);
  };
  $$('[data-eg-toast]').forEach(function (b) {
    b.addEventListener('click', function () { window.egToast(b.getAttribute('data-eg-toast-text') || 'Notification', b.getAttribute('data-eg-toast')); });
  });

  /* ---- Copy to clipboard (webhook URL, one-time token) ---- */
  document.addEventListener('click', function (e) {
    var b = e.target.closest && e.target.closest('[data-eg-copy]');
    if (!b) return;
    var text = b.getAttribute('data-eg-copy');
    function done() { if (window.egToast) window.egToast('Copied to clipboard.', 'success', 2500); }
    function fallback() {
      var i = b.parentNode.querySelector('input'); if (i) { i.focus(); i.select(); try { document.execCommand('copy'); done(); } catch (err) { /* user can copy manually */ } }
    }
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, fallback); else fallback();
  });
})();
