/* Replaces inline on* handlers so the Content-Security-Policy can block inline script. */
(function () {
  "use strict";
  document.addEventListener("submit", function (e) {
    var msg = e.target.getAttribute && e.target.getAttribute("data-confirm-native");
    if (msg && !window.confirm(msg)) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);
  document.addEventListener("submit", function (e) {          /* one submit only */
    var form = e.target;
    if (!form.hasAttribute || !form.hasAttribute("data-once")) return;
    if (form.dataset.busy) { e.preventDefault(); return; }
    form.dataset.busy = "1";
    var button = form.querySelector("button");
    if (button) setTimeout(function () { button.disabled = true; }, 0);
  });
  document.addEventListener("click", function (e) {
    var t = e.target.closest && e.target.closest("[data-toggle-visible]");
    if (t) document.getElementById(t.getAttribute("data-toggle-visible")).classList.toggle("is-visible");
  });
  document.addEventListener("change", function (e) {
    if (e.target.matches && e.target.matches("[data-autosubmit]") && e.target.form) e.target.form.submit();
  });
}());
