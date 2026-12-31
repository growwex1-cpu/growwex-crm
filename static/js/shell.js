/* App shell behaviour: mobile drawer, collapsible desktop sidebar, nav groups, user menu, Ctrl/Cmd+K.
 * Everything degrades gracefully: without JavaScript the sidebar is simply visible on desktop and the
 * <details> groups still open and close. Browser storage may be blocked, so every access is wrapped. */
(function () {
  'use strict';
  var root = document.documentElement;
  var sidebar = document.getElementById('sidebar');
  var toggle = document.getElementById('sidebarToggle');
  var moreBtn = document.getElementById('bottomNavMore');
  var backdrop = document.getElementById('sidebarBackdrop');
  var collapseBtn = document.getElementById('sidebarCollapse');
  var DRAWER_MAX = 900;

  function store(key, value) { try { localStorage.setItem(key, value); } catch (e) { /* ignore */ } }
  function read(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }

  /* ---- Mobile drawer ---- */
  function setDrawer(open) {
    if (!sidebar) return;
    sidebar.classList.toggle('is-open', open);
    if (toggle) { toggle.setAttribute('aria-expanded', open ? 'true' : 'false'); }
    document.body.style.overflow = open ? 'hidden' : '';
  }
  if (toggle) toggle.addEventListener('click', function () { setDrawer(!sidebar.classList.contains('is-open')); });
  if (moreBtn) moreBtn.addEventListener('click', function () { setDrawer(true); });
  if (backdrop) backdrop.addEventListener('click', function () { setDrawer(false); });
  if (sidebar) {
    sidebar.addEventListener('click', function (e) {
      var link = e.target.closest ? e.target.closest('a[href]') : null;
      if (link && window.innerWidth <= DRAWER_MAX) setDrawer(false);
    });
  }
  window.addEventListener('resize', function () {
    if (window.innerWidth > DRAWER_MAX && sidebar && sidebar.classList.contains('is-open')) setDrawer(false);
  });

  /* ---- Collapsible desktop sidebar ---- */
  function setCollapsed(on) {
    if (on) root.dataset.sidebar = 'collapsed'; else delete root.dataset.sidebar;
    if (collapseBtn) {
      collapseBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
      collapseBtn.setAttribute('aria-label', on ? 'Expand sidebar' : 'Collapse sidebar');
    }
    store('kmcrm.sidebar', on ? 'collapsed' : 'expanded');
  }
  if (collapseBtn) {
    collapseBtn.setAttribute('aria-pressed', root.dataset.sidebar === 'collapsed' ? 'true' : 'false');
    collapseBtn.addEventListener('click', function () { setCollapsed(root.dataset.sidebar !== 'collapsed'); });
  }
  /* Tooltips for the icon-only rail: the link text is the label, so mirror it into title. */
  if (sidebar) {
    Array.prototype.forEach.call(sidebar.querySelectorAll('.nav-link'), function (el) {
      var label = (el.textContent || '').replace(/\s+/g, ' ').trim();
      if (label && !el.getAttribute('title')) el.setAttribute('title', label);
    });
    /* In the rail a group header cannot show its sub-menu, so a click expands the sidebar instead. */
    Array.prototype.forEach.call(sidebar.querySelectorAll('details.nav-group > summary'), function (s) {
      s.addEventListener('click', function () {
        if (root.dataset.sidebar === 'collapsed' && window.innerWidth > DRAWER_MAX) setCollapsed(false);
      });
    });
  }

  /* ---- Collapsible nav groups: the server opens the group holding the current page; we only remember
         groups the person opened by hand. ---- */
  Array.prototype.forEach.call(document.querySelectorAll('details.nav-group[data-nav-group]'), function (g) {
    var key = 'kmcrm.nav.' + g.dataset.navGroup;
    if (!g.open && read(key) === '1') g.open = true;
    g.addEventListener('toggle', function () { store(key, g.open ? '1' : '0'); });
  });

  /* ---- Ctrl/Cmd+K focuses the lead search (a plain GET to the existing All/My Leads search) ---- */
  document.addEventListener('keydown', function (e) {
    if ((e.ctrlKey || e.metaKey) && e.key && e.key.toLowerCase() === 'k') {
      var gs = document.getElementById('globalSearch');
      if (gs) { e.preventDefault(); gs.focus(); gs.select(); }
    }
    if (e.key === 'Escape') {
      setDrawer(false);
      closeUserMenu();
    }
  });

  /* ---- User menu ---- */
  var menu = document.getElementById('userMenu');
  var trigger = document.getElementById('userMenuTrigger');
  function closeUserMenu() {
    if (menu && menu.classList.contains('is-open')) {
      menu.classList.remove('is-open');
      if (trigger) trigger.setAttribute('aria-expanded', 'false');
    }
  }
  if (menu && trigger) {
    trigger.addEventListener('click', function () {
      var open = menu.classList.toggle('is-open');
      trigger.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    document.addEventListener('click', function (e) { if (!menu.contains(e.target)) closeUserMenu(); });
  }
})();

/* Keyboard awareness: when the on-screen keyboard covers part of the page, hide the bottom bar and quick-add button. */
(function () {
  var v = window.visualViewport;
  if (!v) return;
  v.addEventListener("resize", function () {
    var el = document.activeElement;
    var typing = !!el && /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName);
    document.body.classList.toggle("kb-open", typing && window.innerHeight - v.height > 150);
  });
}());
