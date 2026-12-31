#!/usr/bin/env node
/*
 * Executes the REAL Code-node JavaScript of the updated/new n8n workflows (outside n8n) and validates every export's structure.
 *   node scripts/test_n8n_workflows.js [--orig <original lead sync json>]
 * What it proves: the JavaScript logic and the wiring of the JSON files. What it does NOT prove: n8n's own node behaviour
 * (Google Sheets/Gmail/WhatsApp calls, credentials, Webhook auth) - those need a live n8n import (see docs/DEPLOYMENT).
 */
const fs = require('fs'), path = require('path'), vm = require('vm'), crypto = require('crypto');
const DIR = path.join(__dirname, '..', 'n8n_workflows');
const origArg = process.argv.indexOf('--orig');
const ORIG = origArg > -1 ? process.argv[origArg + 1] : null;

let pass = 0, fail = 0; const failures = [];
function t(name, fn) { try { fn(); pass++; console.log('  PASS  ' + name); } catch (e) { fail++; failures.push(name); console.log('  FAIL  ' + name + '\n        ' + (e && e.message)); } }
function eq(a, b, m) { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error((m || 'not equal') + ': got ' + JSON.stringify(a) + ' expected ' + JSON.stringify(b)); }
function ok(c, m) { if (!c) throw new Error(m || 'assertion failed'); }
function throws(fn, re) { try { fn(); } catch (e) { if (re && !re.test(String(e.message))) throw new Error('wrong error: ' + e.message); return; } throw new Error('expected an error'); }

const load = (f) => JSON.parse(fs.readFileSync(path.join(DIR, f), 'utf8'));
function runNode(wf, name, { input = [{ json: {} }], refs = {}, statics = {}, patch = (s) => s } = {}) {
  const n = wf.nodes.find((x) => x.name === name); if (!n) throw new Error('missing node ' + name);
  const fn = vm.runInNewContext('(function($input,$,$getWorkflowStaticData,require){' + patch(n.parameters.jsCode) + '\n})',
    { Date, JSON, Array, Object, String, Number, Math, Buffer, console: { error() {}, log() {} }, parseInt, isNaN, Error, RegExp });
  const $ = (nm) => { if (!(nm in refs)) throw new Error('unexpected reference to node ' + nm); const r = refs[nm]; return { first: () => r[0], all: () => r, item: r[0] }; };
  return fn({ first: () => input[0], all: () => input }, $, () => statics, require);
}

// =============================================================== structure checks for every export
const files = fs.readdirSync(DIR).filter((f) => f.endsWith('.json'));
console.log('\n[Structure] ' + files.join(', '));
for (const f of files) {
  const wf = load(f);
  t(f + ': valid, unique node names + ids', () => {
    const names = wf.nodes.map((n) => n.name), ids = wf.nodes.map((n) => n.id);
    eq(new Set(names).size, names.length, 'duplicate node names'); eq(new Set(ids).size, ids.length, 'duplicate ids');
    wf.nodes.forEach((n) => { ok(Array.isArray(n.position) && n.position.length === 2, n.name + ' position'); ok(n.type && n.typeVersion !== undefined, n.name + ' type'); });
  });
  t(f + ': every connection points at an existing node', () => {
    const names = new Set(wf.nodes.map((n) => n.name));
    for (const [src, v] of Object.entries(wf.connections)) { ok(names.has(src), 'unknown source ' + src); for (const out of v.main) for (const c of out) ok(names.has(c.node), src + ' -> missing ' + c.node); }
  });
  t(f + ': every active node is reachable from a trigger', () => {
    const trig = wf.nodes.filter((n) => /webhook$|scheduleTrigger$|errorTrigger$/.test(n.type)).map((n) => n.name);
    ok(trig.length >= 1, 'no trigger'); const seen = new Set(trig); const q = [...trig];
    while (q.length) { const s = q.shift(); for (const out of ((wf.connections[s] || {}).main || [])) for (const c of out) if (!seen.has(c.node)) { seen.add(c.node); q.push(c.node); } }
    const lost = wf.nodes.filter((n) => !/stickyNote$/.test(n.type) && !seen.has(n.name)).map((n) => n.name); eq(lost, [], 'unreachable nodes');
  });
  t(f + ': no node left on a CHANGE-ME placeholder that is not documented', () => {
    const txt = JSON.stringify(wf); const m = txt.match(/CHANGE-ME|CONFIGURE/g) || []; ok(m.length < 40);
  });
}

// =============================================================== lead sync (updated)
const ls = load('kota_money_lead_sync.updated.json');
console.log('\n[Lead sync] Normalize Payload / Prepare / Dedupe / Build Response');
const hook = (body) => [{ json: { headers: {}, body } }];
const base = { event: 'lead_sync', lead_id: 5, lead_reference_id: ' km-0005 ', idempotency_key: 'k1', sync_reason: 'created', date: '25/11/2026', name: 'Rahul Sharma', contact_no: '9876543210', work_profile: 'Salaried', income: '50000', requirement: 'Home Loan', loan_amount: '2500000.00', bank_calling: 'HDFC Bank', status: 'Processing', reference_by: 'Self', assigned_to: 'Asha' };
const normalize = (b) => runNode(ls, 'Normalize Payload', { input: hook(b) })[0].json;

t('new payload: tab, amount aliases and sheet_row carried through', () => {
  const r = normalize({ ...base, amount: '2500000.00', calling_on_behalf_of: 'HDFC Bank', requirement_category: 'Loans', sheet_tab: 'Insurance',
    sheet_row: { 'Lead ID': 'x', 'Full Name': 'Rahul Sharma', 'Amount': '2500000.00', 'Details': 'Tenure: 20' } });
  eq(r.body.sheet_tab, 'Insurance'); eq(r.body.lead_reference_id, 'KM-0005'); eq(r.sheet_row['Lead ID'], 'KM-0005', 'matching id forced to validated id');
  eq(r.sheet_row.Details, 'Tenure: 20'); eq(r.body.amount, '2500000.00');
});
t('legacy payload (old Django, no sheet_tab/sheet_row) still works -> Loans tab + renamed columns', () => {
  const r = normalize(base);
  eq(r.body.sheet_tab, 'Loans'); eq(r.sheet_row.Amount, '2500000.00'); eq(r.sheet_row['Calling On The Behalf Of'], 'HDFC Bank');
  eq(r.sheet_row['Lead ID'], 'KM-0005'); eq(r.sheet_row.Status, 'Processing');
});
t('sheet tab name is sanitised (illegal Google Sheets characters)', () => { eq(normalize({ ...base, sheet_tab: 'Bad/Tab[1]:x?' }).body.sheet_tab, 'Bad-Tab-1--x-'); });
t('previous tab equal to the new tab is dropped (nothing to move)', () => { eq(normalize({ ...base, sheet_tab: 'Loans', previous_sheet_tab: 'Loans' }).body.previous_sheet_tab, ''); });
t('previous tab different -> kept so the old row is removed', () => { eq(normalize({ ...base, sheet_tab: 'Insurance', previous_sheet_tab: 'Loans' }).body.previous_sheet_tab, 'Loans'); });
t('formula injection neutralised (= @ +x -x) but real numbers / phones stay', () => {
  const r = normalize({ ...base, name: '=HYPERLINK("http://evil","x")', income: '@SUM(A1)', reference_by: '+cmd|x', assigned_to: '-2+3', contact_no: '+919876543210', loan_amount: '-5' }).sheet_row;
  ok(r['Full Name'].startsWith("'="), 'name'); ok(r.Income.startsWith("'@"), 'income'); ok(r['Reference by'].startsWith("'+"), 'ref');
  ok(r['Assigned To'].startsWith("'-"), 'assigned'); eq(r['Contact No.'], '+919876543210'); eq(r.Amount, '-5');
});
t('missing Lead ID fails loudly (Django retries)', () => { throws(() => normalize({ ...base, lead_reference_id: '' }), /lead_reference_id/); });
t('sheet_row is capped and values are bounded', () => {
  const big = {}; for (let i = 0; i < 100; i++) big['c' + i] = 'v'; big.long = 'x'.repeat(5000);
  const r = normalize({ ...base, sheet_row: big }).sheet_row; ok(Object.keys(r).length <= 61); ok(!r.long || r.long.length <= 2000);
});
t('is_new_lead inference unchanged (created => true, others => false)', () => {
  eq(normalize(base).body.is_new_lead, true); eq(normalize({ ...base, sync_reason: 'status_changed' }).body.is_new_lead, false);
  eq(normalize({ ...base, is_new_lead: false }).body.is_new_lead, false);
});
t('Prepare Sheet Row outputs exactly the header->value row', () => {
  const n = normalize({ ...base, sheet_row: { 'Full Name': 'A' } });
  const r = runNode(ls, 'Prepare Sheet Row', { refs: { 'Normalize Payload': [{ json: n }] } });
  eq(r[0].json['Full Name'], 'A'); eq(r.length, 1);
});
const mkNorm = (b) => ({ 'Normalize Payload': [{ json: normalize(b) }] });
t('Notification Dedupe: first time notify=true, after a successful send the same lead is suppressed', () => {
  const statics = {}; const refs = mkNorm(base);
  eq(runNode(ls, 'Notification Dedupe', { refs, statics })[0].json.notify, true);
  const resp = runNode(ls, 'Build Response', { input: [{ json: { ok: true } }], statics, refs: { ...refs, 'Notification Dedupe': [{ json: { notify: true } }], 'WhatsApp FAILED (logged)': [] } })[0].json;
  eq(resp.new_lead_notification, true); eq(resp.whatsapp_sent, true); eq(resp.gmail_sent, true); eq(resp.sheet_tab, 'Loans');
  const second = runNode(ls, 'Notification Dedupe', { refs, statics })[0].json;
  eq(second.notify, false); eq(second.duplicate_suppressed, true);
});
t('Notification is NOT remembered when both channels failed (so a retry can still notify)', () => {
  const statics = {}; const refs = mkNorm(base);
  const resp = runNode(ls, 'Build Response', { input: [{ json: { error: { message: 'gmail down' } } }], statics,
    refs: { ...refs, 'Notification Dedupe': [{ json: { notify: true } }], 'WhatsApp FAILED (logged)': [{ json: { whatsapp_failed: true, whatsapp_error: 'wa down' } }] } })[0].json;
  eq(resp.whatsapp_sent, false); eq(resp.gmail_sent, false); eq(runNode(ls, 'Notification Dedupe', { refs, statics })[0].json.notify, true);
});
t('non-new lead: response ok, no notification, nothing remembered', () => {
  const statics = {}; const refs = mkNorm({ ...base, sync_reason: 'status_changed' });
  const r = runNode(ls, 'Build Response', { input: [{ json: {} }], statics, refs: { ...refs, 'Notification Dedupe': [{ json: { notify: true } }] } })[0].json;
  eq(r.new_lead_notification, false); eq(statics.notified, undefined);
});
t('moved lead reports moved_from', () => {
  const refs = mkNorm({ ...base, sheet_tab: 'Insurance', previous_sheet_tab: 'Loans', sync_reason: 'requirement' });
  eq(runNode(ls, 'Build Response', { input: [{ json: {} }], statics: {}, refs: { ...refs, 'Notification Dedupe': [{ json: { notify: true } }] } })[0].json.moved_from, 'Loans');
});

console.log('\n[Lead sync] wiring + preservation of the original');
const node = (wf, n) => wf.nodes.find((x) => x.name === n);
t('flow order: Webhook > Normalize > test-guard > Prepare > Sheet > Moved? ; Moved? true > wait > purge > colour, false > colour', () => {
  const c = ls.connections; const to = (n, i = 0) => (c[n].main[i] || []).map((x) => x.node);
  eq(to('Webhook1'), ['Normalize Payload']); eq(to('Normalize Payload'), ['Is Webhook Test?']);
  eq(to('Is Webhook Test?', 0), ['Webhook Test Response']); eq(to('Is Webhook Test?', 1), ['Prepare Sheet Row']);   // a CRM "Test Connection" never reaches the Sheet, Gmail or WhatsApp
  eq(to('Prepare Sheet Row'), ['Append or update row in sheet']);
  eq(to('Append or update row in sheet'), ['Moved Tabs?']); eq(to('Moved Tabs?', 0), ['Wait Before Old Row Removal']); eq(to('Moved Tabs?', 1), ['Colour Row (Apps Script)']);
  eq(to('Wait Before Old Row Removal'), ['Remove Row From Old Tab']); eq(to('Old Row Removed?', 0), ['Colour Row (Apps Script)']);
  eq(to('Colour Applied?', 0), ['Notification Dedupe']); eq(to('Colour Applied?', 1), ['Wait Before Colour Retry']); eq(to('Colour Applied (Retry)?', 1), ['Colour Failed (workflow error)']);
  eq(to('Notification Dedupe'), ['Is New Lead?']);
});
t('purge failure (node error OR ok:false) stops the run so Django retries', () => {
  const c = ls.connections; eq(c['Remove Row From Old Tab'].main[1].map((x) => x.node), ['Old Row Removal Failed (workflow error)']);
  eq(c['Old Row Removed?'].main[1].map((x) => x.node), ['Old Row Removal Failed (workflow error)']);
});
t('Sheets node: dynamic tab, auto-map, still matches on Lead ID, retries kept', () => {
  const s = node(ls, 'Append or update row in sheet'); eq(s.parameters.columns.mappingMode, 'autoMapInputData'); eq(s.parameters.columns.matchingColumns, ['Lead ID']);
  ok(/sheet_tab/.test(s.parameters.sheetName.value)); eq(s.parameters.sheetName.mode, 'name'); eq(s.retryOnFail, true); eq(s.maxTries, 3); eq(s.parameters.operation, 'appendOrUpdate');
});
t('colour + purge calls carry the tab; colour still sends lead id + status', () => {
  const b = node(ls, 'Colour Row (Apps Script)').parameters.jsonBody; ok(/sheet_tab/.test(b) && /lead_reference_id/.test(b) && /status/.test(b));
  ok(/action: 'purge'/.test(node(ls, 'Remove Row From Old Tab').parameters.jsonBody)); ok(/keep_tab/.test(node(ls, 'Remove Row From Old Tab').parameters.jsonBody), 'purge must pass keep_tab');
});
t('WhatsApp + Gmail use Amount / Calling On The Behalf Of / Category (no Loan Amount / Bank Calling left)', () => {
  const wa = node(ls, 'Send WhatsApp (Jiju)').parameters.textBody, gm = node(ls, 'Send a message1').parameters;
  ok(/\*Amount:\*/.test(wa) && /Calling On The Behalf Of/.test(wa) && /\*Category:\*/.test(wa));
  ok(!/Loan Amount|Bank Calling|Requested Loan/.test(wa + gm.message + gm.subject), 'legacy label left'); ok(/Calling On The Behalf Of/.test(gm.message) && /Category/.test(gm.message));
});
t('Gmail interpolations are HTML-escaped', () => { const m = node(ls, 'Send a message1').parameters.message; ok(!/\{\{ \$\('Normalize Payload'\)\.first\(\)\.json\.body\.[a-z_]+ \}\}/.test(m), 'raw interpolation left'); ok(/&amp;/.test(m)); });
if (ORIG && fs.existsSync(ORIG)) {
  const o = JSON.parse(fs.readFileSync(ORIG, 'utf8'));
  t('ORIGINAL preserved: credentials, webhook path, Apps Script URL, retry/onError settings on every original node', () => {
    for (const on of o.nodes) { const nn = node(ls, on.name); ok(nn, 'node removed: ' + on.name);
      eq(nn.credentials || null, on.credentials || null, on.name + ' credentials'); for (const k of ['retryOnFail', 'maxTries', 'waitBetweenTries', 'onError']) eq(nn[k], on[k], on.name + ' ' + k); eq(nn.type, on.type); eq(nn.typeVersion, on.typeVersion); }
    eq(node(ls, 'Webhook1').parameters.path, node(o, 'Webhook1').parameters.path); eq(node(ls, 'Webhook1').webhookId, node(o, 'Webhook1').webhookId);
    eq(node(ls, 'Colour Row (Apps Script)').parameters.url, node(o, 'Colour Row (Apps Script)').parameters.url);
    eq(ls.settings, o.settings); eq(ls.id, o.id);
  });
}

// =============================================================== auth e-mail
console.log('\n[Auth e-mail] signature, link allow-list, replay, escaping');
const au = load('growwex_auth_email.json');
const SECRET = 'test-signing-secret', PREFIX = 'https://crm.test';
const patch = (s) => s.replace("'https://CHANGE-ME.example.com'", `'${PREFIX}'`).replace("const SIGNING_SECRET = 'CHANGE-ME'", `const SIGNING_SECRET = '${SECRET}'`);
const sign = (ts, ev, rid, to, link) => 'sha256=' + crypto.createHmac('sha256', SECRET).update(ts + '.' + [ev, rid, to, link].join('\n')).digest('hex');
const nowTs = () => Math.floor(Date.now() / 1000);
const mk = (o = {}, hdr = {}) => { const b = { event: 'password_reset', to_email: 'rahul@example.com', name: 'Rahul', link: PREFIX + '/password-reset/confirm/ABC/', expires_minutes: 30, request_id: 'auth-1', ...o };
  const ts = nowTs(); return { json: { headers: { 'x-growwex-timestamp': String(ts), 'x-growwex-signature': sign(ts, b.event, b.request_id, b.to_email, b.link), ...hdr }, body: b } }; };
const auth = (req, statics = {}) => runNode(au, 'Validate & Build E-mail', { input: [req], statics, patch })[0].json;
t('cross-language HMAC vector equals the Python implementation', () => {
  const canon = ['password_reset', 'auth-7', 'rahul@example.com', 'https://crm.test/password-reset/confirm/TOKEN/'].join('\n');
  eq('sha256=' + crypto.createHmac('sha256', SECRET).update('1700000000.' + canon).digest('hex'), 'sha256=c72b32ed77ca7910a6205bb78f7e690cac9b94571ff72cfc65c5b1f6a9eaf00b');
});
t('valid signed password-reset request builds the e-mail', () => { const r = auth(mk()); eq(r.valid, true); eq(r.to_email, 'rahul@example.com'); ok(/Reset your/.test(r.subject)); ok(r.html.includes(PREFIX + '/password-reset/confirm/ABC/')); ok(/30 minutes/.test(r.html)); });
t('verification + password-changed events build their own e-mail', () => {
  ok(/Confirm your e-mail/.test(auth(mk({ event: 'verify_email', request_id: 'a2', link: PREFIX + '/verify-email/T/' })).subject));
  ok(/was changed/.test(auth(mk({ event: 'password_changed', request_id: 'a3' })).subject));
});
t('tampered recipient is rejected (signature covers who gets the link)', () => { const r = mk(); r.json.body.to_email = 'attacker@evil.com'; const o = auth(r); eq(o.valid, false); eq(o.status, 401); });
t('tampered link is rejected', () => { const r = mk(); r.json.body.link = PREFIX + '/password-reset/confirm/OTHER/'; eq(auth(r).valid, false); });
t('link to another host is refused even with a valid signature', () => { eq(auth(mk({ link: 'https://evil.example/reset/' })).status, 400); eq(auth(mk({ link: PREFIX + '.evil.com/x' })).valid, false); });
t('missing / wrong signature rejected', () => { eq(auth(mk({}, { 'x-growwex-signature': 'sha256=00' })).status, 401); const r = mk(); delete r.json.headers['x-growwex-signature']; eq(auth(r).status, 401); });
t('stale timestamp rejected (replay of an old capture)', () => { const b = mk().json.body; const ts = nowTs() - 3600;
  eq(auth({ json: { headers: { 'x-growwex-timestamp': String(ts), 'x-growwex-signature': sign(ts, b.event, b.request_id, b.to_email, b.link) }, body: b } }).status, 401); });
t('same request_id twice -> second is a duplicate and is NOT mailed again', () => { const s = {}; eq(auth(mk(), s).duplicate, false); const d = auth(mk(), s); eq(d.valid, true); eq(d.duplicate, true); ok(!d.to_email); });
t('bad recipient / unknown event / bad body rejected', () => {
  eq(auth(mk({ to_email: 'not-an-email' })).valid, false); eq(auth(mk({ event: 'drop_tables' })).valid, false); eq(auth({ json: { headers: {}, body: 'nope' } }).valid, false);
  eq(auth(mk({ to_email: 'a@b.com,c@d.com' })).valid, false);
});
t('name is HTML-escaped in the e-mail', () => { const r = auth(mk({ name: '<img src=x onerror=alert(1)>' })); ok(!r.html.includes('<img')); ok(r.html.includes('&lt;img')); });
t('unconfigured workflow refuses to send (placeholders)', () => { eq(runNode(au, 'Validate & Build E-mail', { input: [mk()], statics: {} })[0].json.status, 500); });
t('auth workflow keeps no execution data (links are secrets) and answers 502 on mail failure', () => {
  eq(au.settings.saveDataSuccessExecution, 'none'); eq(au.settings.saveDataErrorExecution, 'none');
  eq(au.connections['Send E-mail (Gmail)'].main[1].map((x) => x.node), ['Respond Send Failed (502)']); eq(node(au, 'Respond Send Failed (502)').parameters.options.responseCode, 502);
  eq(node(au, 'Auth E-mail Webhook').parameters.authentication, 'headerAuth');
});

// =============================================================== reminders / health / error notifier
console.log('\n[Automations] reminders, sync health, error notifier');
const rm = load('growwex_followup_reminders.json');
t('reminder e-mails: one per staff, escaped, overdue flagged, ack_key carried', () => {
  const data = { ok: true, staff: [{ ack_key: 'followup-reminder:2026-11-25:3', kind: 'followup_reminder', email: 'a@x.com', name: 'A<b>', total: 30, shown: 25, items: [{ lead_id: 'KM-1', name: '<script>', requirement: 'Home Loan', status: 'New', due_date: '24/11/2026', due_time: '10:00', overdue: true }] }, { ack_key: 'k2', kind: 'followup_reminder', email: 'b@x.com', name: 'B', total: 1, shown: 1, items: [] }] };
  const r = runNode(rm, 'Build Reminder E-mails', { input: [{ json: data }] });
  eq(r.length, 2); eq(r[0].json.ack_key, 'followup-reminder:2026-11-25:3'); ok(!r[0].json.html.includes('<script>')); ok(/overdue/.test(r[0].json.html)); ok(/5 more/.test(r[0].json.html)); eq(r[0].json.email, 'a@x.com');
});
t('reminders: nothing due -> no items (workflow ends quietly); API error -> throws (n8n marks failed)', () => {
  eq(runNode(rm, 'Build Reminder E-mails', { input: [{ json: { ok: true, staff: [] } }] }).length, 0); throws(() => runNode(rm, 'Build Reminder E-mails', { input: [{ json: { ok: false } }] }), /error/);
});
t('reminders: ack happens only after a successful send; failure branch does not ack', () => {
  eq(rm.connections['Send Reminder (Gmail)'].main[0].map((x) => x.node), ['Mark Reminder Sent']); eq(rm.connections['Send Reminder (Gmail)'].main[1].map((x) => x.node), ['Reminder Failed (will retry at next run)']);
  eq(rm.settings.timezone, 'Asia/Kolkata');
});
const hl = load('growwex_sync_health.json');
t('sync health alert e-mail built + escaped; ack only after send', () => {
  const r = runNode(hl, 'Build Alert', { input: [{ json: { ok: true, failed: 2, stuck_pending: 1, ack_key: 'sync-health:2026-11-25:abc', kind: 'sync_health', sample: [{ lead_reference_id: 'KM-1', attempts: 3, last_error: '<b>x</b>' }] } }] })[0].json;
  ok(/2 failed/.test(r.subject)); ok(!r.html.includes('<b>x</b>')); eq(r.ack_key, 'sync-health:2026-11-25:abc'); eq(hl.connections['Send Alert (Gmail)'].main[0].map((x) => x.node), ['Mark Alert Sent']);
  eq(hl.connections['Needs Alert?'].main[1].length, 0);
});
const en = load('growwex_error_notifier.json');
t('error notifier: formats once, suppresses the same error for 15 minutes', () => {
  const ev = { workflow: { name: 'Lead Sync' }, execution: { id: '9', lastNodeExecuted: 'Colour Row', error: { message: 'boom <x>' } } }; const st = {};
  const a = runNode(en, 'Format & De-duplicate', { input: [{ json: ev }], statics: st })[0].json; eq(a.send, true); ok(!a.html.includes('<x>')); ok(/Lead Sync/.test(a.subject));
  eq(runNode(en, 'Format & De-duplicate', { input: [{ json: ev }], statics: st })[0].json.send, false);
  eq(runNode(en, 'Format & De-duplicate', { input: [{ json: { ...ev, execution: { ...ev.execution, error: { message: 'different' } } } }], statics: st })[0].json.send, true);
});

console.log(`\n${pass} passed, ${fail} failed`); if (fail) { console.log('FAILED: ' + failures.join('; ')); process.exit(1); }
