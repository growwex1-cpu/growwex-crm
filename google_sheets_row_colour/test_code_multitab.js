// Multi-tab behaviour of Code.gs against a mock Spreadsheet with several named tabs:  node test_code_multitab.js
const fs = require('fs'), vm = require('vm'), assert = require('assert');

function makeSheet(name, data) {
  const bg = data.map(r => r.map(() => null));
  const sh = {
    name, bg, data, frozen: 0,
    getName: () => sh.name, setName: (n) => { sh.name = n; },
    getLastRow: () => data.length, getLastColumn: () => (data[0] ? data[0].length : 0),
    deleteRow(r) { data.splice(r - 1, 1); bg.splice(r - 1, 1); },
    setFrozenRows(n) { sh.frozen = n; },
    getRange(r, c, nr = 1, nc = 1) {
      return {
        getDisplayValues: () => data.slice(r - 1, r - 1 + nr).map(x => x.slice(c - 1, c - 1 + nc).map(String)),
        getValues: () => data.slice(r - 1, r - 1 + nr).map(x => x.slice(c - 1, c - 1 + nc)),
        getDisplayValue: () => String(data[r - 1][c - 1]),
        setValues(v) { v.forEach((row, i) => { data[r - 1 + i] = data[r - 1 + i] || []; row.forEach((x, j) => { data[r - 1 + i][c - 1 + j] = x; }); }); },
        setFontWeight() {},
        setBackground(col) { for (let i = 0; i < nr; i++) for (let j = 0; j < nc; j++) bg[r - 1 + i][c - 1 + j] = col; },
        setBackgrounds(g) { g.forEach((row, i) => row.forEach((v, j) => { bg[r - 1 + i][c - 1 + j] = v; })); },
      };
    },
  };
  return sh;
}
function world(sheets, props = { WEBHOOK_SECRET: 's3cret' }) {
  const ss = { sheets,
    getSheets: () => ss.sheets, getSheetByName: n => ss.sheets.find(s => s.name === n) || null,
    insertSheet(n) { const s = makeSheet(n, [[]]); s.data.length = 0; ss.sheets.push(s); return s; } };
  const ctx = {
    SpreadsheetApp: { getActiveSpreadsheet: () => ss, openById() {}, getUi() { throw 0; } },
    PropertiesService: { getScriptProperties: () => ({ getProperty: k => props[k] }) },
    LockService: { getScriptLock: () => ({ waitLock() {}, releaseLock() {} }) },
    ContentService: { MimeType: { JSON: 'json' }, createTextOutput: s => ({ text: s, setMimeType() { return this; } }) },
    console: { log() {} },
  };
  vm.createContext(ctx); vm.runInContext(fs.readFileSync(__dirname + '/Code.gs', 'utf8'), ctx);
  return { ss, ctx, post: b => JSON.parse(ctx.doPost({ postData: { contents: JSON.stringify(b) } }).text) };
}
const G = '#D9EAD3', R = '#F4CCCC', Y = '#FFF2CC';
const H = ['Lead ID', 'Date (DD/MM/YYYY)', 'Full Name', 'Contact No.', 'Work Profile', 'Income', 'Requirement', 'Amount', 'Calling On The Behalf Of', 'Status', 'Reference by', 'Assigned To', 'Category', 'Details'];
const row = (id, status) => [id, '25/11/2026', 'N', '9', 'S', '1', 'Req', '100', 'X', status, 'me', 'a', '', ''];
const allEq = (a, v) => a.every(x => x === v);
let n = 0; const t = (name, fn) => { fn(); n++; console.log('  PASS  ' + name); };

// ---------- colour on the right tab
{
  const loans = makeSheet('Loans', [H, row('KM-1', 'New')]), ins = makeSheet('Insurance', [H, row('KM-1', 'New'), row('KM-2', 'New')]);
  const { post } = world([loans, ins]);
  t('colour goes to the named tab only (same Lead ID can exist on another tab)', () => {
    const r = post({ secret: 's3cret', lead_reference_id: 'KM-2', status: 'Approved', sheet_tab: 'Insurance' });
    assert(r.ok && r.sheet_tab === 'Insurance'); assert(allEq(ins.bg[2], G)); assert(allEq(ins.bg[1], null) && allEq(loans.bg[1], null));
  });
  t('Approved=green, Rejected=red, Processing=yellow on a non-default tab', () => {
    post({ secret: 's3cret', lead_reference_id: 'KM-1', status: 'Processing', sheet_tab: 'Insurance' }); assert(allEq(ins.bg[1], Y));
    post({ secret: 's3cret', lead_reference_id: 'KM-1', status: 'Rejected', sheet_tab: 'Insurance' }); assert(allEq(ins.bg[1], R));
    post({ secret: 's3cret', lead_reference_id: 'KM-1', status: 'Approved', sheet_tab: 'Insurance' }); assert(allEq(ins.bg[1], G));
    assert(allEq(loans.bg[1], null), 'other tab untouched');
  });
  t('unknown tab -> clear error, no colouring anywhere', () => {
    const r = post({ secret: 's3cret', lead_reference_id: 'KM-1', status: 'Approved', sheet_tab: 'Nope' }); assert(!r.ok && /not found/.test(r.error));
  });
  t('lead missing on the named tab -> NOT_FOUND (n8n then fails + retries)', () => {
    const r = post({ secret: 's3cret', lead_reference_id: 'KM-2', status: 'Approved', sheet_tab: 'Loans' }); assert(!r.ok && r.code === 'NOT_FOUND');
  });
  t('legacy call without sheet_tab still colours the first tab', () => {
    const r = post({ secret: 's3cret', lead_reference_id: 'KM-1', status: 'Approved' }); assert(r.ok); assert(allEq(loans.bg[1], G));
  });
}

// ---------- purge (lead moved category)
{
  const loans = makeSheet('Loans', [H, row('KM-1', 'Approved'), row('KM-10', 'New')]), ins = makeSheet('Insurance', [H]);
  const { post } = world([loans, ins]);
  t('purge refuses while the new tab does not have the row yet (never deletes the only copy)', () => {
    const r = post({ secret: 's3cret', action: 'purge', lead_reference_id: 'KM-1', sheet_tab: 'Loans', keep_tab: 'Insurance' });
    assert(!r.ok && r.code === 'KEEP_COPY_MISSING'); assert.strictEqual(loans.data.length, 3);
  });
  ins.data.push(row('KM-1', 'Approved')); ins.bg.push(H.map(() => null));
  t('purge removes exactly that Lead ID from the old tab (KM-10 untouched, header untouched)', () => {
    const r = post({ secret: 's3cret', action: 'purge', lead_reference_id: 'km-1', sheet_tab: 'Loans', keep_tab: 'Insurance' });
    assert(r.ok && r.rows_removed === 1); assert.deepStrictEqual(loans.data.map(x => x[0]), ['Lead ID', 'KM-10']); assert.strictEqual(ins.data.length, 2);
  });
  t('purge is idempotent (second call removes 0 and still ok)', () => {
    const r = post({ secret: 's3cret', action: 'purge', lead_reference_id: 'KM-1', sheet_tab: 'Loans', keep_tab: 'Insurance' }); assert(r.ok && r.rows_removed === 0);
  });
  t('purge of a tab that no longer exists is ok (nothing to remove)', () => {
    const r = post({ secret: 's3cret', action: 'purge', lead_reference_id: 'KM-1', sheet_tab: 'Gone', keep_tab: 'Insurance' }); assert(r.ok && r.rows_removed === 0);
  });
  t('purge needs the secret, an id and a tab; same-tab purge refused', () => {
    assert(!post({ action: 'purge', lead_reference_id: 'KM-1', sheet_tab: 'Loans' }).ok);
    assert(!post({ secret: 's3cret', action: 'purge', sheet_tab: 'Loans' }).ok);
    assert(!post({ secret: 's3cret', action: 'purge', lead_reference_id: 'KM-1' }).ok);
    assert(post({ secret: 's3cret', action: 'purge', lead_reference_id: 'KM-1', sheet_tab: 'Loans', keep_tab: 'Loans' }).code === 'SAME_TAB');
  });
}

// ---------- setupTabs on a pre-upgrade spreadsheet
{
  const legacyHeaders = ['Lead ID', 'Date (DD/MM/YYYY)', 'Full Name', 'Contact No.', 'Work Profile', 'Income', 'Requirement', 'Loan Amount', 'Bank Calling', 'Status', 'Reference by', 'Assigned To'];
  const sheet1 = makeSheet('Sheet1', [legacyHeaders, ['KM-1001', '01/10/2026', 'Rahul', '9', 'S', '1', 'Home Loan', '2500000', 'HDFC', 'Approved', 'me', 'a']]);
  const before = JSON.stringify(sheet1.data[1]);
  const { ss, ctx, post } = world([sheet1]);
  t('setupTabs: Sheet1 renamed to Loans, headers renamed, Category/Details appended, data row untouched', () => {
    const log = ctx.setupTabs(); assert(log.length >= 3);
    assert.strictEqual(sheet1.name, 'Loans'); assert.strictEqual(sheet1.data[0][7], 'Amount'); assert.strictEqual(sheet1.data[0][8], 'Calling On The Behalf Of');
    assert.deepStrictEqual(sheet1.data[0].slice(-2), ['Category', 'Details']); assert.strictEqual(JSON.stringify(sheet1.data[1].slice(0, 12)), before); assert.strictEqual(sheet1.frozen, 1);
  });
  t('setupTabs: all six tabs exist with the standard header', () => {
    ['Loans', 'Insurance', 'Property', 'Investments', 'Credit Cards', 'Industrial & Business Planning'].forEach(nm => { const s = ss.getSheetByName(nm); assert(s, nm); assert.deepStrictEqual(s.data[0], H); });
  });
  t('setupTabs is idempotent (second run changes nothing)', () => {
    const snap = JSON.stringify(ss.sheets.map(s => s.data)); const log = ctx.setupTabs(); assert.strictEqual(JSON.stringify(ss.sheets.map(s => s.data)), snap); assert(/Nothing to do/.test(log[0]));
  });
  t('after setup the old workflow-style call (no tab) and the new tabbed call both colour the migrated row', () => {
    assert(post({ secret: 's3cret', lead_reference_id: 'KM-1001', status: 'Rejected' }).ok);
    assert(post({ secret: 's3cret', lead_reference_id: 'KM-1001', status: 'Approved', sheet_tab: 'Loans' }).ok); assert(allEq(sheet1.bg[1], G));
  });
  t('recolourAllRows covers every lead tab and skips headers', () => {
    ss.getSheetByName('Insurance').data.push(row('KM-5', 'Processing')); ss.getSheetByName('Insurance').bg.push(H.map(() => null));
    assert.strictEqual(ctx.recolourAllRows(), 2); assert(allEq(ss.getSheetByName('Insurance').bg[1], Y)); assert(allEq(ss.getSheetByName('Insurance').bg[0], null));
  });
}
console.log(`\n${n} multi-tab tests passed`);
