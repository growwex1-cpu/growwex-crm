/* Sign-in page behaviour (progressive enhancement: the form works fully without this file).
   1. Password show/hide toggle - only changes the input's `type`, so the typed value, caret, password-manager
      and autocomplete behaviour are untouched.
   2. Submit button loading state - stops double submits and gives feedback while the server responds. */
(function () {
  "use strict";

  document.querySelectorAll("[data-password-toggle]").forEach(function (btn) {
    var input = document.getElementById(btn.getAttribute("aria-controls"));
    if (!input) return;
    var showIcon = btn.querySelector("[data-icon-show]");
    var hideIcon = btn.querySelector("[data-icon-hide]");
    btn.hidden = false;

    function setVisible(visible) {
      input.type = visible ? "text" : "password";
      var label = visible ? "Hide password" : "Show password";
      btn.setAttribute("aria-label", label);
      btn.title = label;
      showIcon.hidden = visible;
      hideIcon.hidden = !visible;
    }

    btn.addEventListener("click", function () {
      var start = input.selectionStart, end = input.selectionEnd, hadFocus = document.activeElement === input;
      setVisible(input.type === "password");
      if (hadFocus) { input.focus(); try { input.setSelectionRange(start, end); } catch (e) {} }
    });

    // Never leave a password readable after the page is restored from the back/forward cache.
    window.addEventListener("pageshow", function () { setVisible(false); });
  });

  document.querySelectorAll("form[data-auth-form]").forEach(function (form) {
    var submit = form.querySelector("[data-submit]");
    if (!submit) return;

    function reset() {
      submit.classList.remove("is-loading");
      submit.removeAttribute("aria-disabled");
      submit.removeAttribute("aria-busy");
    }

    form.addEventListener("submit", function (event) {
      if (submit.classList.contains("is-loading")) { event.preventDefault(); return; }
      submit.classList.add("is-loading");
      submit.setAttribute("aria-disabled", "true");
      submit.setAttribute("aria-busy", "true");
    });
    window.addEventListener("pageshow", reset);   // Back button after a submit
  });
})();

/* Recovery codes: copy / download happen entirely in the browser. */
(function () {
  "use strict";
  var list = document.querySelector("[data-codes]");
  if (!list) return;
  var text = Array.prototype.map.call(list.children, function (li) { return li.textContent.trim(); }).join("\n") + "\n";
  var status = document.querySelector("[data-codes-status]");
  var copy = document.querySelector("[data-copy-codes]"), save = document.querySelector("[data-download-codes]");
  if (copy && navigator.clipboard) {
    copy.hidden = false;
    copy.addEventListener("click", function () {
      navigator.clipboard.writeText(text).then(function () { status.textContent = "Copied."; },
        function () { status.textContent = "Could not copy. Please select the codes manually."; });
    });
  }
  if (save) {
    save.hidden = false;
    save.addEventListener("click", function () {
      var a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
      a.download = "growwex-recovery-codes.txt";
      a.click();
      URL.revokeObjectURL(a.href);
    });
  }
}());
