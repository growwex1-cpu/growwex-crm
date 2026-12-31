/* Workspace switcher behaviour. Permissions are enforced by the server; this only opens and closes the panel. */
(function () {
  "use strict";
  var root = document.querySelector("[data-ws]");
  if (!root) return;
  var trigger = root.querySelector(".ws-trigger"), panel = root.querySelector(".ws-panel"), backdrop = root.querySelector(".ws-backdrop");
  var phone = window.matchMedia("(max-width: 767px)"), overflow = "";
  /* On <body> so no header (sticky, filtered or clipped) can cut it off. */
  document.body.appendChild(backdrop);
  document.body.appendChild(panel);

  function isOpen() { return !panel.hidden; }
  function place() {
    if (phone.matches) { panel.style.left = panel.style.top = panel.style.maxHeight = ""; return; }
    var r = trigger.getBoundingClientRect();
    panel.style.left = Math.max(8, Math.min(r.left, window.innerWidth - panel.offsetWidth - 8)) + "px";
    panel.style.top = (r.bottom + 6) + "px";
    panel.style.maxHeight = (window.innerHeight - r.bottom - 14) + "px";
  }
  function modal(on) {
    Array.prototype.forEach.call(document.body.children, function (el) {
      if (el !== panel && el !== backdrop && el.tagName !== "SCRIPT") el.inert = on;
    });
    if (on) { overflow = document.body.style.overflow; document.body.style.overflow = document.documentElement.style.overflow = "hidden"; }
    else { document.body.style.overflow = overflow; document.documentElement.style.overflow = ""; }
    if (on) panel.setAttribute("aria-modal", "true"); else panel.removeAttribute("aria-modal");
  }
  function open() {
    panel.hidden = false; backdrop.hidden = false; place();
    if (phone.matches) modal(true);
    void panel.offsetWidth;               /* let the transition start from the closed position */
    panel.classList.add("is-open");
    trigger.setAttribute("aria-expanded", "true");
    (panel.querySelector("a[aria-current]") || panel).focus({ preventScroll: true });
  }
  function close(restore) {
    if (!isOpen()) return;
    panel.classList.remove("is-open"); panel.hidden = true; backdrop.hidden = true;
    if (panel.hasAttribute("aria-modal")) modal(false);
    trigger.setAttribute("aria-expanded", "false");
    if (restore) trigger.focus();
  }
  trigger.addEventListener("click", function () { if (isOpen()) close(true); else open(); });
  backdrop.addEventListener("click", function () { close(true); });
  panel.querySelector(".ws-close").addEventListener("click", function () { close(true); });
  panel.addEventListener("click", function (e) { if (e.target.closest("a[href]")) close(false); });
  document.addEventListener("click", function (e) { if (isOpen() && !panel.contains(e.target) && !trigger.contains(e.target)) close(false); });
  document.addEventListener("keydown", function (e) {
    if (!isOpen()) return;
    if (e.key === "Escape") { e.preventDefault(); close(true); return; }
    var items = Array.prototype.filter.call(panel.querySelectorAll("a[href], summary, button"), function (el) { return el.tagName === "SUMMARY" || !el.closest("details:not([open])") ? el.getClientRects().length > 0 : false; });
    var i = items.indexOf(document.activeElement), n = items.length, next = null;
    if (e.key === "ArrowDown") next = items[(i + 1) % n];
    else if (e.key === "ArrowUp") next = items[(i <= 0 ? n : i) - 1];
    else if (e.key === "Home") next = items[0];
    else if (e.key === "End") next = items[n - 1];
    else if (e.key === "Tab") {
      if (phone.matches) { if (e.shiftKey && i <= 0) next = items[n - 1]; else if (!e.shiftKey && i === n - 1) next = items[0]; }
      else if ((e.shiftKey && i <= 0) || (!e.shiftKey && i === n - 1)) { close(true); return; }
    }
    if (next) { e.preventDefault(); next.focus(); }
  });
  phone.addEventListener("change", function () { close(false); });
  window.addEventListener("resize", function () { if (isOpen()) place(); });
  window.addEventListener("pageshow", function (e) { if (e.persisted) close(false); });
}());
