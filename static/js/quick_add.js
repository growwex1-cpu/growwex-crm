/* Quick-add button and drawer. The form inside is the real server page; nothing is validated or saved here. */
(function () {
  "use strict";
  var root = document.querySelector("[data-qa]");
  if (!root) return;
  var fab = root.querySelector(".qa-fab"), menu = root.querySelector(".qa-menu"), drawer = root.querySelector(".qa-drawer");
  var frame = drawer.querySelector("iframe"), loading = drawer.querySelector(".qa-loading"), ask = drawer.querySelector(".qa-discard");
  var title = drawer.querySelector("#qaTitle");
  var url = "", dirty = false, saved = false;
  document.body.classList.add("has-qa");

  function showMenu(on) { menu.hidden = !on; fab.setAttribute("aria-expanded", on ? "true" : "false"); if (on) menu.querySelector("button").focus(); }
  function load() {
    dirty = false; ask.hidden = true; loading.hidden = false;
    if (frame.contentWindow) frame.contentWindow.location.replace(url); else frame.src = url;
  }
  /* The on-screen keyboard shrinks the visual viewport: keep the drawer inside what is actually visible. */
  function fit() {
    var v = window.visualViewport;
    if (!v || !drawer.open || window.innerWidth >= 768) { drawer.style.height = drawer.style.bottom = ""; return; }
    var hidden = Math.max(0, window.innerHeight - v.height - v.offsetTop);
    drawer.style.bottom = hidden + "px";
    drawer.style.height = hidden > 80 ? v.height + "px" : "";
  }
  function open(button) {
    url = button.getAttribute("data-qa-open");
    title.textContent = button.getAttribute("data-title");
    showMenu(false);
    drawer.showModal();
    document.documentElement.classList.add("qa-lock");
    load(); fit();
  }
  function close(force) {
    if (dirty && !force) { ask.hidden = false; ask.querySelector("[data-qa-keep]").focus(); return; }
    dirty = false;
    drawer.close();
    document.documentElement.classList.remove("qa-lock");
    frame.contentWindow.location.replace("about:blank");
    if (saved) window.location.reload(); else fab.focus();
  }

  fab.addEventListener("click", function () { showMenu(menu.hidden); });
  menu.addEventListener("click", function (e) { var b = e.target.closest("[data-qa-open]"); if (b) open(b); });
  document.addEventListener("click", function (e) { if (!menu.hidden && !root.contains(e.target)) showMenu(false); });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    if (drawer.open) { e.preventDefault(); close(false); }
    else if (!menu.hidden) { showMenu(false); fab.focus(); }
  });
  drawer.addEventListener("cancel", function (e) { e.preventDefault(); close(false); });
  drawer.addEventListener("click", function (e) {
    if (e.target === drawer) close(false);                       /* backdrop */
    else if (e.target.closest(".qa-x")) close(false);
    else if (e.target.closest("[data-qa-keep]")) { ask.hidden = true; frame.focus(); }
    else if (e.target.closest("[data-qa-discard]")) close(true);
  });
  frame.addEventListener("load", function () {
    if (!drawer.open) return;
    var doc;
    try { doc = frame.contentDocument; if (doc.URL === "about:blank") return; } catch (err) { doc = null; }
    if (!doc || !doc.querySelector("[data-qa-page]")) {          /* sign-in, two-step or attendance page: show it full screen */
      window.location.assign(url.replace("?embed=1", ""));
      return;
    }
    loading.hidden = true;
    if (doc.querySelector("[data-qa-done]")) { saved = true; dirty = false; return; }
    if (doc.querySelector(".field-error, .dup-warning, .alert-warning")) dirty = true;   /* what they typed is still unsaved */
    ["input", "change"].forEach(function (name) { doc.addEventListener(name, function () { dirty = true; }); });
  });
  window.addEventListener("message", function (e) {
    if (e.origin !== window.location.origin || e.source !== frame.contentWindow || !e.data) return;
    if (e.data.qa === "close") close(false);
    else if (e.data.qa === "finish") close(true);
    else if (e.data.qa === "again") load();
  });
  window.addEventListener("beforeunload", function (e) { if (drawer.open && dirty) { e.preventDefault(); e.returnValue = ""; } });
  if (window.visualViewport) { window.visualViewport.addEventListener("resize", fit); window.visualViewport.addEventListener("scroll", fit); }
}());
