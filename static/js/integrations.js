/* Settings > Integrations > n8n Automation.
   Only talks to this CRM's own endpoints (the form's action URLs); no webhook URL ever exists in the page or in this file. */
(function () {
  "use strict";

  function csrfToken(form) {
    var input = form.querySelector('input[name="csrfmiddlewaretoken"]');
    return input ? input.value : "";
  }

  function show(out, ok, text) {
    out.textContent = text;
    out.classList.remove("is-ok", "is-bad");
    out.classList.add(ok ? "is-ok" : "is-bad");
  }

  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-wh-test]");
    if (!btn) return;
    event.preventDefault();
    var form = btn.closest("form");
    var card = btn.closest("[data-wh-card]");
    var out = card.querySelector("[data-wh-result]");
    var badge = card.querySelector("[data-wh-badge]");
    var label = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Testing\u2026";
    out.textContent = "";
    out.classList.remove("is-ok", "is-bad");

    fetch(btn.getAttribute("formaction"), {
      method: "POST",
      credentials: "same-origin",
      headers: { "X-CSRFToken": csrfToken(form), "X-Requested-With": "XMLHttpRequest", "Accept": "application/json" },
      body: new FormData()
    })
      .then(function (response) {
        if (!response.ok) throw new Error("HTTP " + response.status);
        return response.json();
      })
      .then(function (data) {
        var detail = data.message;
        if (data.elapsed_ms != null) detail += " (" + data.elapsed_ms + " ms)";
        show(out, data.ok, detail);
        if (badge) {
          badge.textContent = data.status_label;
          badge.className = "badge " + data.status_css;
        }
      })
      .catch(function () {
        show(out, false, "The test could not be run. Reload the page and try again.");
      })
      .then(function () {
        btn.disabled = false;
        btn.textContent = label;
      });
  });

  // Enable / Disable switch saves immediately (a blank URL field keeps the stored URL).
  document.addEventListener("change", function (event) {
    var sw = event.target.closest("[data-wh-switch]");
    if (!sw) return;
    var form = sw.closest("form");
    var text = sw.parentElement.querySelector("span:last-child");
    if (text) text.textContent = sw.checked ? "Enabled" : "Disabled";
    if (form.requestSubmit) form.requestSubmit(); else form.submit();
  });

  document.addEventListener("submit", function (event) {
    var message = event.target.getAttribute && event.target.getAttribute("data-wh-confirm");
    if (message && !window.confirm(message)) event.preventDefault();
  });
})();
