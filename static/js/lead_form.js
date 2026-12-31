/* Create / Edit Lead: searchable requirement (ARIA combobox) + conditional fields.
   Data comes from json_script blocks (reqCatalog / reqValues / reqErrors). The SERVER re-validates everything. */
(function () {
  'use strict';
  var form = document.getElementById('leadForm');
  var catEl = document.getElementById('reqCatalog');
  if (!form || !catEl) return;

  var catalog = JSON.parse(catEl.textContent || '{}');
  var values = JSON.parse((document.getElementById('reqValues') || {}).textContent || '{}');
  var errors = JSON.parse((document.getElementById('reqErrors') || {}).textContent || '{}');
  var reqs = catalog.requirements || [];
  var byId = {};
  reqs.forEach(function (r) { byId[String(r.id)] = r; });

  var input = document.getElementById('reqSearch');
  var list = document.getElementById('reqList');
  var clearBtn = document.getElementById('reqClear');
  var hiddenRef = form.querySelector('[name="requirement_ref"]');
  var hiddenName = form.querySelector('[name="requirement"]');
  var amount = form.querySelector('[name="loan_amount"]');
  var calling = form.querySelector('[name="bank_calling"]');
  var amountStar = document.getElementById('amountStar');
  var callingStar = document.getElementById('callingStar');
  var amountHint = document.getElementById('amountHint');
  var box = document.getElementById('dynamicFields');
  var active = -1, shown = [], current = null;

  function el(tag, attrs, text) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    if (text != null) n.textContent = text;
    return n;
  }

  /* ---------- conditional fields ---------- */
  function snapshot() {                      // keep what the user already typed when the requirement changes
    box.querySelectorAll('[name^="df_"]').forEach(function (n) { values[n.name] = n.value; });
  }
  function renderFields(req) {
    snapshot();
    box.textContent = '';
    if (!req) return;
    req.fields.forEach(function (f) {
      var name = 'df_' + f.key, id = 'id_' + name;
      var group = el('div', { 'class': 'field-group' + (f.type === 'textarea' ? ' span-2' : '') });
      var label = el('label', { 'for': id }, f.label);
      if (f.required) label.appendChild(el('span', { 'class': 'req-star', 'aria-hidden': 'true' }, ' *'));
      group.appendChild(label);
      var ctl;
      if (f.type === 'select') {
        ctl = el('select', { id: id, name: name });
        ctl.appendChild(el('option', { value: '' }, '— Select —'));
        f.options.forEach(function (o) { ctl.appendChild(el('option', { value: o }, o)); });
      } else if (f.type === 'yesno') {
        ctl = el('select', { id: id, name: name });
        [['', '— Select —'], ['Yes', 'Yes'], ['No', 'No']].forEach(function (o) { ctl.appendChild(el('option', { value: o[0] }, o[1])); });
      } else if (f.type === 'textarea') {
        ctl = el('textarea', { id: id, name: name, rows: '2', maxlength: '2000' });
      } else {
        ctl = el('input', { id: id, name: name, type: 'text', maxlength: '500', autocomplete: 'off' });
        if (f.type === 'number' || f.type === 'amount') ctl.setAttribute('inputmode', 'decimal');
        if (f.type === 'date') { ctl.setAttribute('placeholder', 'DD/MM/YYYY'); ctl.setAttribute('inputmode', 'numeric'); }
      }
      if (f.placeholder && f.type !== 'date') ctl.setAttribute('placeholder', f.placeholder);
      ctl.value = values[name] != null ? values[name] : '';
      group.appendChild(ctl);
      if (f.help) group.appendChild(el('div', { 'class': 'help-text' }, f.help));
      if (errors[name]) group.appendChild(el('div', { 'class': 'field-error' }, errors[name]));
      box.appendChild(group);
    });
  }

  /* ---------- selection ---------- */
  function select(req, keepText) {
    current = req || null;
    hiddenRef.value = req ? req.id : '';
    hiddenName.value = req ? req.name : '';
    if (req && !keepText) input.value = req.name;
    clearBtn.hidden = !req && !input.value;
    var amtReq = req ? req.amount_required : true, callReq = req ? req.calling_required : true;
    amountStar.hidden = !amtReq; callingStar.hidden = !callReq;
    amountHint.textContent = req && req.amount_hint ? req.amount_hint : '';
    renderFields(req);
  }

  /* ---------- listbox ---------- */
  function close() { list.hidden = true; input.setAttribute('aria-expanded', 'false'); input.removeAttribute('aria-activedescendant'); active = -1; }
  function setActive(i) {
    var items = list.querySelectorAll('[role="option"]');
    items.forEach(function (n) { n.setAttribute('aria-selected', 'false'); });
    if (i < 0 || i >= items.length) { active = -1; input.removeAttribute('aria-activedescendant'); return; }
    active = i; items[i].setAttribute('aria-selected', 'true'); input.setAttribute('aria-activedescendant', items[i].id);
    items[i].scrollIntoView({ block: 'nearest' });
  }
  function open() {
    var q = input.value;
    if (current && q === current.name) q = '';            // re-opening a chosen value shows everything
    shown = GrowwexReqSearch.search(q, reqs, 60);
    list.textContent = '';
    if (!shown.length) {
      list.appendChild(el('li', { 'class': 'req-empty', role: 'presentation' }, 'No match. Try another word, or ask an admin to add this requirement.'));
    }
    var lastCat = null;
    shown.forEach(function (r, i) {
      if (r.category !== lastCat) { lastCat = r.category; list.appendChild(el('li', { 'class': 'req-group', role: 'presentation' }, r.category)); }
      var li = el('li', { id: 'req-opt-' + r.id, role: 'option', 'aria-selected': 'false', 'data-i': String(i), 'class': 'req-opt' });
      li.appendChild(el('span', { 'class': 'req-opt-name' }, r.name));
      if (r.name_hi) li.appendChild(el('span', { 'class': 'req-opt-hi' }, r.name_hi));
      list.appendChild(li);
    });
    list.hidden = false; input.setAttribute('aria-expanded', 'true'); active = -1;
  }
  list.addEventListener('mousedown', function (e) {     // mousedown (not click) so the input keeps focus / blur doesn't race
    var li = e.target.closest('[role="option"]');
    if (!li) return;
    e.preventDefault();
    select(shown[Number(li.getAttribute('data-i'))]); close();
  });
  input.addEventListener('input', function () {
    if (current && input.value !== current.name) { select(null, true); }   // typing again un-selects, never keeps a stale id
    clearBtn.hidden = !input.value; open();
  });
  input.addEventListener('focus', open);
  input.addEventListener('blur', function () { setTimeout(close, 120); });
  input.addEventListener('keydown', function (e) {
    if (e.key === 'ArrowDown') { e.preventDefault(); if (list.hidden) open(); setActive(Math.min(active + 1, shown.length - 1)); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(Math.max(active - 1, 0)); }
    else if (e.key === 'Enter') { if (!list.hidden && active >= 0) { e.preventDefault(); select(shown[active]); close(); } else if (!list.hidden && shown.length === 1) { e.preventDefault(); select(shown[0]); close(); } }
    else if (e.key === 'Escape') { close(); }
  });
  clearBtn.addEventListener('click', function () { input.value = ''; select(null, true); input.focus(); });

  /* ---------- client-side guard (UX only; the server is authoritative) ---------- */
  form.addEventListener('submit', function (e) {
    var legacy = form.getAttribute('data-legacy-requirement');   // old lead whose free-text requirement is kept as is
    if (hiddenRef.value || (legacy && hiddenName.value)) return;
    e.preventDefault(); e.stopImmediatePropagation();
    input.focus(); open();
    if (!form.querySelector('.req-client-error')) {
      input.closest('.field-group').appendChild(
        el('div', { 'class': 'field-error req-client-error', role: 'alert' }, 'Choose a requirement from the list.'));
    }
    var b = document.getElementById('leadSubmitBtn'); if (b) b.disabled = false;
  }, true);

  /* ---------- initial state ---------- */
  var preset = hiddenName.value;
  var initial = form.getAttribute('data-selected-requirement') || '';
  if (initial && byId[initial]) {
    select(byId[initial]);
  } else {
    select(null, true);
    var legacyText = form.getAttribute('data-legacy-requirement');
    if (legacyText) { input.value = legacyText; hiddenName.value = legacyText; clearBtn.hidden = false; }
    else if (preset) { input.value = preset; clearBtn.hidden = false; }   // e.g. a contact's free text: shown, but a list choice is required
  }
})();
