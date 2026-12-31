/* Runs inside the drawer. Talks only to the same-origin parent. */
(function () {
  "use strict";
  function tell(type) { if (window.parent !== window) window.parent.postMessage({ qa: type }, window.location.origin); }
  document.querySelectorAll("form[method=post]").forEach(function (form) {
    var sent = false;
    form.addEventListener("submit", function (e) {
      if (sent) { e.preventDefault(); return; }
      sent = true;
      var b = form.querySelector("[type=submit]");
      if (b) setTimeout(function () { b.disabled = true; b.setAttribute("aria-busy", "true"); b.textContent = "Saving…"; }, 0);
    });
  });
  document.addEventListener("click", function (e) {
    if (e.target.closest("[data-qa-cancel]")) { e.preventDefault(); tell("close"); }
    else if (e.target.closest("[data-qa-finish]")) tell("finish");
    else if (e.target.closest("[data-qa-again]")) tell("again");
    else { var a = e.target.closest("a[href]"); if (a && !a.target && a.getAttribute("href").charAt(0) !== "#") a.target = "_top"; }
  });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && !e.defaultPrevented) { e.preventDefault(); tell("close"); } });
  document.addEventListener("focusin", function (e) {
    if (e.target.matches("input,select,textarea")) setTimeout(function () { e.target.scrollIntoView({ block: "nearest" }); }, 300);
  });
  var first = document.querySelector("[data-qa-done] h2, .field-error, .dup-warning, .alert-warning");
  if (first) { first.scrollIntoView({ block: "center" }); if (first.focus) first.focus(); }
}());
