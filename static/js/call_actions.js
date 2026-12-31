/* Call / WhatsApp Call buttons. The links work on their own (tel: / wa.me). This script only RECORDS the attempt
 * (fire-and-forget, never blocks or alters the navigation). A WhatsApp click is logged as "chat opened", never as a call. */
(function () {
  'use strict';
  function csrf() {
    var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    var el = document.querySelector('input[name=csrfmiddlewaretoken]');
    return el ? el.value : '';
  }
  document.addEventListener('click', function (ev) {
    var a = ev.target.closest && ev.target.closest('.call-actions a.call-btn');
    if (!a) return;
    var wrap = a.closest('.call-actions');
    var url = wrap && wrap.getAttribute('data-attempt-url');
    if (!url) return;
    try {
      var body = new URLSearchParams({ channel: a.getAttribute('data-channel') || 'call' });
      fetch(url, { method: 'POST', credentials: 'same-origin', keepalive: true,
                   headers: { 'X-CSRFToken': csrf(), 'X-Requested-With': 'fetch' }, body: body });
    } catch (e) { /* the link still works */ }
  });
})();
