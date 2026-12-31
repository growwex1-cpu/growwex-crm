/* Passkey ceremonies. The browser and operating system handle biometrics; only signed public-key data is sent. */
(function () {
  "use strict";
  function dec(s) { s = s.replace(/-/g, "+").replace(/_/g, "/"); while (s.length % 4) { s += "="; }
    return Uint8Array.from(atob(s), function (c) { return c.charCodeAt(0); }); }
  function enc(buf) { return btoa(String.fromCharCode.apply(null, new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""); }
  function ids(list) { return (list || []).map(function (c) { return Object.assign({}, c, { id: dec(c.id) }); }); }

  function post(box, url, body) {
    var token = box.querySelector("[name=csrfmiddlewaretoken]").value;
    return fetch(url, { method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json", "X-CSRFToken": token },
      body: JSON.stringify(body) }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (!r.ok) { throw new Error(d.error || d.detail || "The request failed. Please reload and try again."); }
          return d; }); });
  }

  function run(box) {
    var register = box.dataset.passkey === "register";
    var purpose = box.dataset.purpose || "login";
    var pwd = box.querySelector("[data-passkey-password]") || (box.dataset.passwordFrom && document.querySelector(box.dataset.passwordFrom));
    var name = box.querySelector("[data-passkey-name]");
    return post(box, box.dataset.options, { purpose: purpose, password: pwd ? pwd.value : "" }).then(function (o) {
      o.challenge = dec(o.challenge);
      if (register) {
        o.user.id = dec(o.user.id); o.excludeCredentials = ids(o.excludeCredentials);
        return navigator.credentials.create({ publicKey: o });
      }
      o.allowCredentials = ids(o.allowCredentials);
      return navigator.credentials.get({ publicKey: o });
    }).then(function (c) {
      var r = c.response, out = { clientDataJSON: enc(r.clientDataJSON) };
      if (register) {
        out.attestationObject = enc(r.attestationObject);
        out.transports = r.getTransports ? r.getTransports() : [];
      } else {
        out.authenticatorData = enc(r.authenticatorData); out.signature = enc(r.signature);
        out.userHandle = r.userHandle ? enc(r.userHandle) : null;
      }
      return post(box, box.dataset.verify, { purpose: purpose, next: box.dataset.next || "", name: name ? name.value : "",
        credential: { id: c.id, rawId: enc(c.rawId), type: c.type, response: out } });
    }).then(function (d) { window.location.assign(d.redirect); });
  }

  document.querySelectorAll("[data-passkey]").forEach(function (box) {
    var button = box.querySelector("[data-passkey-go]"), error = box.querySelector("[data-passkey-error]");
    function fail(text) { error.textContent = text; error.hidden = false; }
    if (!window.PublicKeyCredential) {
      button.disabled = true; fail("This browser or connection does not support passkeys. Use another method."); return;
    }
    button.addEventListener("click", function () {
      button.disabled = true; error.hidden = true; button.classList.add("is-loading");
      run(box).catch(function (e) {
        fail(e && e.name === "NotAllowedError" ? "The passkey request was cancelled or timed out. Try again or use another method."
          : e && e.name === "InvalidStateError" ? "This device already has a passkey for your account."
          : (e && e.message) || "Passkey could not be used.");
        button.disabled = false; button.classList.remove("is-loading");
      });
    });
  });
}());
