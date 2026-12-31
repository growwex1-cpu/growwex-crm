#!/usr/bin/env node
/*
 * Runs the REAL Code-node JavaScript of an n8n "WhatsApp Delivery Status" export against mocked Meta payloads, outside n8n.
 * It does not contact n8n, Meta or anyone, and prints no secret: the verify token is read from the export in memory only.
 *
 *   node scripts/n8n_workflow_harness.js <workflow.json> [--json]
 *
 * It mimics only what the code uses: $input.first(), $('Classify Request').all(), and the Webhook node v2 output shape
 * { headers, params, query, body }. Routing (IF node) is evaluated exactly as the export defines it (has_statuses).
 * Limits: this proves what the JavaScript does; it is not n8n and does not test n8n's own webhook, auth or credential handling.
 */
const fs = require('fs');
const vm = require('vm');

const file = process.argv[2];
const asJson = process.argv.includes('--json');
if (!file) { console.error('usage: node n8n_workflow_harness.js <workflow.json> [--json]'); process.exit(2); }
const wf = JSON.parse(fs.readFileSync(file, 'utf8'));
const node = (name) => wf.nodes.find((n) => n.name === name);
const code = (name) => { const n = node(name); if (!n) throw new Error('missing node: ' + name); return n.parameters.jsCode; };

function runCode(name, items, classifyItems) {
  const fn = vm.runInNewContext('(function($input,$){' + code(name) + '\n})', { Date, JSON, Array, Object, String, Number, Math });
  const $ = (nm) => { if (nm !== 'Classify Request') throw new Error('unexpected reference to ' + nm); return { all: () => classifyItems, first: () => classifyItems[0] }; };
  return fn({ first: () => items[0], all: () => items }, $);
}

// the verify token lives in the export; keep it in memory to build a *valid* verification request, never print it
const m = /EXPECTED_VERIFY_TOKEN\s*=\s*'([^']*)'/.exec(code('Classify Request'));
const TOKEN = m ? m[1] : '';
const NOW = 1700000000;
const meta = { display_phone_number: '919800000000', phone_number_id: '111222333' };
const wa = (value) => ({ object: 'whatsapp_business_account', entry: [{ id: '999', changes: [{ field: 'messages', value: { messaging_product: 'whatsapp', metadata: meta, ...value } }] }] });
const msg = (id, text) => ({ from: '919876543210', id, timestamp: String(NOW), type: 'text', text: { body: text } });
const st = (id, status, extra = {}) => ({ id, status, timestamp: String(NOW + 1), recipient_id: '919876543210', ...extra });
const post = (body, headers = {}) => ({ json: { headers: { 'content-type': 'application/json', ...headers }, params: {}, query: {}, body } });
const get = (q) => ({ json: { headers: {}, params: {}, query: q, body: {} } });

// How the file wires "Respond OK (200)": through the "Has statuses[]?" IF node (original) or straight to BOTH extractors (patched)
const okTargets = ((wf.connections['Respond OK (200)'] || { main: [[]] }).main[0] || []).map((c) => c.node);
const bothWired = okTargets.includes('Extract Statuses') && okTargets.includes('Process Incoming Message');

// Evaluate the workflow's routing for one request, exactly as this file wires it
function route(request) {
  const cl = runCode('Classify Request', [request], null);
  const c = cl[0].json;
  const result = { event_type: c.event_type, is_verification: c.is_verification, valid: c.valid, status_count: c.status_count, message_count: c.message_count, statuses: [], messages: [], route: '' };
  if (c.is_verification) { result.route = c.valid ? 'Respond Challenge (200)' : 'Respond Forbidden (403)'; return result; }
  // Respond OK (200), then either both extractors (patched wiring) or the "Has statuses[]?" IF node (has_statuses === true)
  if (bothWired) {
    result.route = 'Extract Statuses + Process Incoming Message';
    result.statuses = runCode('Extract Statuses', cl, cl); result.messages = runCode('Process Incoming Message', cl, cl);
  } else if (c.has_statuses) { result.route = 'Extract Statuses'; result.statuses = runCode('Extract Statuses', cl, cl); }
  else { result.route = 'Process Incoming Message'; result.messages = runCode('Process Incoming Message', cl, cl); }
  return result;
}
// Same request if BOTH branches are wired after "Respond OK" (the proposed routing fix): each node only extracts its own type
function processBoth(request) {
  const cl = runCode('Classify Request', [request], null);
  return { statuses: runCode('Extract Statuses', cl, cl), messages: runCode('Process Incoming Message', cl, cl) };
}
const hasIf = !!node('Has statuses[]?');
const cases = {};
const q = (mode, token, ch) => ({ 'hub.mode': mode, 'hub.verify_token': token, 'hub.challenge': ch });

cases.get_verification_valid = route(get(q('subscribe', TOKEN, '424242')));
cases.get_verification_wrong_token = route(get(q('subscribe', 'definitely-not-the-token', '424242')));
cases.incoming_message = route(post(wa({ contacts: [{ profile: { name: 'Asha' }, wa_id: '919876543210' }], messages: [msg('wamid.IN1', 'Namaste')] })));
for (const s of ['sent', 'delivered', 'read']) cases['status_' + s] = route(post(wa({ statuses: [st('wamid.OUT1', s)] })));
cases.status_failed = route(post(wa({ statuses: [st('wamid.OUT2', 'failed', { errors: [{ code: 131047, title: 'Re-engagement message', message: 'x', error_data: { details: 'window closed' } }] })] })));
const mixed = wa({ messages: [msg('wamid.MIX_M', 'Reply')], statuses: [st('wamid.MIX_S', 'delivered')] });
cases.mixed_messages_and_statuses_as_wired = route(post(mixed));
cases.mixed_if_both_branches_were_wired = processBoth(post(mixed));
const twoEntries = { object: 'whatsapp_business_account', entry: [
  { id: '999', changes: [{ field: 'messages', value: { messaging_product: 'whatsapp', metadata: meta, statuses: [st('wamid.E1', 'read')] } }] },
  { id: '999', changes: [{ field: 'messages', value: { messaging_product: 'whatsapp', metadata: meta, messages: [msg('wamid.E2', 'Hi')] } }] }] };
cases.two_entries_one_status_one_message_as_wired = route(post(twoEntries));
cases.forwarded_by_growwex_same_as_direct = route(post(wa({ statuses: [st('wamid.OUT1', 'delivered')] }),
  { 'x-hub-signature-256': 'sha256=abc', 'x-growwex-forwarded': '1', 'x-growwex-gateway-token': 'ignored-by-the-code', 'x-growwex-event-id': 'e1' }));
cases.duplicate_delivery_processed_twice = [route(post(wa({ messages: [msg('wamid.DUP', 'x')] }))).messages.length, route(post(wa({ messages: [msg('wamid.DUP', 'x')] }))).messages.length];
cases.other_payload_field = route(post({ object: 'whatsapp_business_account', entry: [{ id: '1', changes: [{ field: 'account_update', value: {} }] }] }));
cases.unknown_payload = route(post({ hello: 'world' }));

const summary = (r) => Array.isArray(r) ? r : (r.route !== undefined
  ? { event_type: r.event_type, route: r.route, valid: r.valid, statuses: r.statuses.map((x) => x.json.status + ':' + x.json.message_id), messages: r.messages.map((x) => x.json.message_id + ':' + x.json.message_text) }
  : { statuses: r.statuses.map((x) => x.json.status + ':' + x.json.message_id), messages: r.messages.map((x) => x.json.message_id + ':' + x.json.message_text) });
const out = {};
for (const [k, v] of Object.entries(cases)) out[k] = summary(v);
const hooks = wf.nodes.filter((n) => /webhook$/.test(n.type)).map((n) => ({ name: n.name, path: n.parameters.path, methods: n.parameters.multipleMethods ? 'GET+POST' : (n.parameters.httpMethod || 'GET'), auth: n.parameters.authentication || 'none', feeds_classify: ((wf.connections[n.name] || { main: [] }).main || []).some((b) => b.some((c) => c.node === 'Classify Request')) }));
out._meta = { webhooks: hooks, ok_wired_to: okTargets, both_branches_wired: bothWired, has_statuses_if_node: hasIf, verify_token_found_in_code: TOKEN.length > 0, verify_token_length: TOKEN.length };
out._failed_error_fields = (cases.status_failed.statuses[0] || { json: {} }).json.error_code;
if (asJson) { console.log(JSON.stringify(out, null, 1)); } else { for (const [k, v] of Object.entries(out)) console.log(k.padEnd(52), JSON.stringify(v)); }
