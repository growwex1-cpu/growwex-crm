#!/usr/bin/env python3
"""Generates the four NEW n8n workflows (auth e-mail, follow-up reminders, sync health, error notifier)."""
import json, os, sys

OUT = sys.argv[1]
GMAIL = {"gmailOAuth2": {"id": "rrrpFZKN3TuAAzdC", "name": "Gmail account"}}   # same Gmail credential the lead-sync flow uses
API_CRED = {"httpHeaderAuth": {"id": "CONFIGURE", "name": "Growwex CRM API key"}}
ADMIN_MAIL = "Kotamoney1@gmail.com"
CRM = "https://CHANGE-ME.example.com"

def node(i, name, typ, ver, pos, params, **extra):
    n = {"parameters": params, "id": f"c3000001-0000-4000-8000-{i:012d}", "name": name, "type": typ, "typeVersion": ver, "position": list(pos)}
    n.update(extra)
    return n

def conn(**kw):
    return {src: {"main": [[{"node": t, "type": "main", "index": 0} for t in out] for out in outs]} for src, outs in kw.items()}

def if_node(i, name, pos, left, op):
    return node(i, name, "n8n-nodes-base.if", 2, pos, {"conditions": {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 1},
        "conditions": [{"id": f"c3000001-0000-4000-8000-{i:012d}-c", "leftValue": left, "rightValue": "", "operator": op}], "combinator": "and"}, "options": {}})

TRUE_OP = {"type": "boolean", "operation": "true", "singleValue": True}
RETRY = dict(retryOnFail=True, maxTries=3, waitBetweenTries=3000)
def write(fname, wf):
    wf.update({"pinData": {}, "active": False, "meta": {"templateCredsSetupCompleted": False}, "tags": []})
    json.dump(wf, open(os.path.join(OUT, fname), "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    print("wrote", fname, len(wf["nodes"]), "nodes")

ESC = "const esc = (s) => String(s == null ? '' : s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\"/g,'&quot;');"

# =============================================================== 1. auth e-mail
AUTH_CODE = r"""// CONFIGURE BEFORE ACTIVATING --------------------------------------------------------------------------
const ALLOWED_LINK_PREFIX = 'https://CHANGE-ME.example.com';   // your CRM public URL (no trailing slash). Links to anywhere else are refused.
const SIGNING_SECRET = 'CHANGE-ME';                              // must equal N8N_WEBHOOK_SECRET in the CRM environment
const REQUIRE_HMAC = true;                                       // needs the Node 'crypto' module (n8n Cloud: allowed; self-hosted: NODE_FUNCTION_ALLOW_BUILTIN=crypto)
const MAX_SKEW_SECONDS = 300;
const BRAND = 'Kota Money CRM';
// -----------------------------------------------------------------------------------------------------------
""" + ESC + r"""
const bad = (status, error) => [{ json: { valid: false, status, error } }];
if (ALLOWED_LINK_PREFIX.includes('CHANGE-ME') || (REQUIRE_HMAC && SIGNING_SECRET === 'CHANGE-ME')) return bad(500, 'workflow not configured');

const req = $input.first().json;
const h = req.headers || {};
let b = req.body;
if (typeof b === 'string') { try { b = JSON.parse(b); } catch (e) { b = null; } }
if (!b || typeof b !== 'object') return bad(400, 'invalid body');

const event = String(b.event || '');
if (!['password_reset', 'verify_email', 'password_changed'].includes(event)) return bad(400, 'unknown event');
const to = String(b.to_email || '').trim();
if (to.length > 254 || !/^[^\s@<>"',;]+@[^\s@<>"',;]+\.[^\s@<>"',;]+$/.test(to)) return bad(400, 'invalid recipient');
const link = String(b.link || '');
if (!(link === ALLOWED_LINK_PREFIX || link.startsWith(ALLOWED_LINK_PREFIX + '/'))) return bad(400, 'link not allowed');
const requestId = String(b.request_id || '').slice(0, 64);
if (!requestId) return bad(400, 'missing request_id');

const ts = parseInt(h['x-growwex-timestamp'], 10);
const now = Math.floor(Date.now() / 1000);
if (!Number.isFinite(ts) || Math.abs(now - ts) > MAX_SKEW_SECONDS) return bad(401, 'stale or missing timestamp');
if (REQUIRE_HMAC) {
  let crypto;
  try { crypto = require('crypto'); } catch (e) { return bad(500, 'crypto module unavailable'); }
  const message = ts + '.' + [event, requestId, to, link].join('\n');
  const expected = 'sha256=' + crypto.createHmac('sha256', SIGNING_SECRET).update(message).digest('hex');
  const got = String(h['x-growwex-signature'] || '');
  const a = Buffer.from(expected), c = Buffer.from(got);
  if (a.length !== c.length || !crypto.timingSafeEqual(a, c)) return bad(401, 'bad signature');
}

// Replay / duplicate protection: the same request id is never mailed twice.
const st = $getWorkflowStaticData('global');
st.seen = st.seen || {};
for (const k of Object.keys(st.seen)) if (now - st.seen[k] > 900) delete st.seen[k];
if (st.seen[requestId]) return [{ json: { valid: true, duplicate: true, request_id: requestId } }];
st.seen[requestId] = now;

const name = esc(String(b.name || 'there').slice(0, 80));
const mins = parseInt(b.expires_minutes, 10) || 30;
const lifetime = mins >= 120 ? Math.round(mins / 60) + ' hours' : mins + ' minutes';
const shell = (title, body, button) => `<div style="font-family:Arial,Helvetica,sans-serif;max-width:560px;margin:0 auto;color:#222;">
<div style="background:#1f2937;color:#fff;padding:18px 22px;border-radius:12px 12px 0 0;font-size:20px;font-weight:bold;">${esc(BRAND)}</div>
<div style="border:1px solid #e5e7eb;border-top:none;padding:22px;border-radius:0 0 12px 12px;font-size:15px;line-height:1.6;">
<p style="margin-top:0;">Hello ${name},</p>${body}${button}
<p style="font-size:12px;color:#6b7280;margin-bottom:0;">${esc(title)} - sent automatically, please do not reply.</p></div></div>`;
const btn = (label) => `<p style="margin:24px 0;"><a href="${esc(link)}" style="background:#2563eb;color:#fff;padding:12px 22px;border-radius:8px;text-decoration:none;font-weight:bold;display:inline-block;">${esc(label)}</a></p>
<p style="font-size:13px;color:#6b7280;">Or paste this link into your browser:<br><span style="word-break:break-all;">${esc(link)}</span></p>`;

let subject, html;
if (event === 'password_reset') {
  subject = 'Reset your ' + BRAND + ' password';
  html = shell('Password reset', `<p>We received a request to reset your password. This link works <strong>once</strong> and expires in <strong>${lifetime}</strong>.</p>${b.initiated_by_admin ? '<p>An administrator requested this reset for you.</p>' : ''}`, btn('Choose a new password'))
    .replace('</div></div>', '<p style="font-size:13px;color:#6b7280;">If you did not ask for this, ignore this e-mail - your password stays as it is.</p></div></div>');
} else if (event === 'verify_email') {
  subject = 'Confirm your e-mail for ' + BRAND;
  html = shell('E-mail verification', `<p>Please confirm that this is your e-mail address. It will be used to send you password-reset links. The link expires in <strong>${lifetime}</strong>.</p>`, btn('Confirm e-mail'));
} else {
  subject = 'Your ' + BRAND + ' password was changed';
  html = shell('Security notice', `<p>Your password was just changed${b.initiated_by_admin ? ' by an administrator' : ''}. You were signed out on all devices.</p><p>If this was not expected, contact your administrator immediately.</p>`, '');
}
return [{ json: { valid: true, duplicate: false, to_email: to, subject, html, request_id: requestId, event } }];"""

def respond(i, name, pos, code, body_expr):
    return node(i, name, "n8n-nodes-base.respondToWebhook", 1.4, pos,
                {"respondWith": "json", "responseBody": body_expr, "options": {"responseCode": code}})

auth = {"name": "Growwex - Auth E-mail (password reset & verification)", "nodes": [
    node(1, "Auth E-mail Webhook", "n8n-nodes-base.webhook", 2.1, (0, 200),
         {"httpMethod": "POST", "path": "growwex-auth-email", "authentication": "headerAuth", "responseMode": "responseNode", "options": {}},
         credentials={"httpHeaderAuth": {"id": "CONFIGURE", "name": "Growwex Auth E-mail Key"}}, webhookId="growwex-auth-email"),
    node(2, "Validate & Build E-mail", "n8n-nodes-base.code", 2, (224, 200), {"jsCode": AUTH_CODE}),
    if_node(3, "Valid?", (448, 200), "={{ $json.valid }}", TRUE_OP),
    if_node(4, "Duplicate?", (672, 120), "={{ $json.duplicate === true }}", TRUE_OP),
    node(5, "Send E-mail (Gmail)", "n8n-nodes-base.gmail", 2.2, (896, 200),
         {"sendTo": "={{ $json.to_email }}", "subject": "={{ $json.subject }}", "message": "={{ $json.html }}", "options": {"appendAttribution": False}},
         credentials=GMAIL, onError="continueErrorOutput", **RETRY),
    respond(6, "Respond OK", (1120, 120), 200, "={{ JSON.stringify({ ok: true, request_id: $('Validate & Build E-mail').first().json.request_id }) }}"),
    respond(7, "Respond Duplicate (not re-sent)", (896, 40), 200, "={{ JSON.stringify({ ok: true, duplicate: true }) }}"),
    respond(8, "Respond Send Failed (502)", (1120, 300), 502, "={{ JSON.stringify({ ok: false, error: 'mail provider rejected the message' }) }}"),
    respond(9, "Respond Rejected", (672, 340), 400, "={{ JSON.stringify({ ok: false, error: $json.error || 'rejected' }) }}"),
], "connections": conn(**{
    "Auth E-mail Webhook": [["Validate & Build E-mail"]], "Validate & Build E-mail": [["Valid?"]],
    "Valid?": [["Duplicate?"], ["Respond Rejected"]], "Duplicate?": [["Respond Duplicate (not re-sent)"], ["Send E-mail (Gmail)"]],
    "Send E-mail (Gmail)": [["Respond OK"], ["Respond Send Failed (502)"]]}),
 # The e-mailed links are secrets: never keep execution data (success or error) for this workflow.
 "settings": {"executionOrder": "v1", "saveDataSuccessExecution": "none", "saveDataErrorExecution": "none", "saveManualExecutions": False, "executionTimeout": 60}}
write("growwex_auth_email.json", auth)

# =============================================================== 2. follow-up reminders
REM_CODE = ESC + r"""
const data = $input.first().json;
if (!data || data.ok !== true) throw new Error('followups-due returned an error: ' + JSON.stringify(data).slice(0, 300));
const rows = (items) => items.map((i) => `<tr><td style="padding:8px;border-bottom:1px solid #eee;">${esc(i.lead_id)}</td><td style="padding:8px;border-bottom:1px solid #eee;">${esc(i.name)}</td><td style="padding:8px;border-bottom:1px solid #eee;">${esc(i.requirement)}</td><td style="padding:8px;border-bottom:1px solid #eee;">${esc(i.status)}</td><td style="padding:8px;border-bottom:1px solid #eee;${i.overdue ? 'color:#b91c1c;font-weight:bold;' : ''}">${esc(i.due_date)}${i.due_time ? ' ' + esc(i.due_time) : ''}${i.overdue ? ' (overdue)' : ''}</td></tr>`).join('');
return (data.staff || []).map((s) => ({ json: {
  ack_key: s.ack_key, kind: s.kind, email: s.email,
  subject: `Follow-ups due today: ${s.total} lead${s.total === 1 ? '' : 's'}`,
  html: `<div style="font-family:Arial,Helvetica,sans-serif;max-width:680px;margin:0 auto;color:#222;"><p>Hello ${esc(s.name)},</p><p>You have <strong>${s.total}</strong> follow-up${s.total === 1 ? '' : 's'} due today or overdue.</p><table style="width:100%;border-collapse:collapse;font-size:14px;"><tr style="background:#f3f4f6;text-align:left;"><th style="padding:8px;">Lead</th><th style="padding:8px;">Name</th><th style="padding:8px;">Requirement</th><th style="padding:8px;">Status</th><th style="padding:8px;">Due</th></tr>${rows(s.items)}</table>${s.total > s.shown ? `<p>+ ${s.total - s.shown} more in the CRM.</p>` : ''}<p style="font-size:12px;color:#6b7280;">Open the CRM to update each lead. Sent automatically.</p></div>`
} }));"""
rem = {"name": "Growwex - Follow-up Reminders", "nodes": [
    node(1, "Schedule 09:00 and 15:00 IST", "n8n-nodes-base.scheduleTrigger", 1.2, (0, 200),
         {"rule": {"interval": [{"field": "cronExpression", "expression": "0 9,15 * * *"}]}}),
    node(2, "Get Due Follow-ups", "n8n-nodes-base.httpRequest", 4.2, (224, 200),
         {"method": "GET", "url": CRM + "/api/automation/followups-due/", "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth", "options": {"timeout": 30000}},
         credentials=API_CRED, **RETRY),
    node(3, "Build Reminder E-mails", "n8n-nodes-base.code", 2, (448, 200), {"jsCode": REM_CODE}),
    node(4, "Send Reminder (Gmail)", "n8n-nodes-base.gmail", 2.2, (672, 200),
         {"sendTo": "={{ $json.email }}", "subject": "={{ $json.subject }}", "message": "={{ $json.html }}", "options": {"appendAttribution": False}},
         credentials=GMAIL, onError="continueErrorOutput", **RETRY),
    node(5, "Mark Reminder Sent", "n8n-nodes-base.httpRequest", 4.2, (896, 120),
         {"method": "POST", "url": CRM + "/api/automation/ack/", "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth",
          "sendBody": True, "specifyBody": "json",
          "jsonBody": "={{ JSON.stringify({ ack_key: $('Build Reminder E-mails').item.json.ack_key, kind: $('Build Reminder E-mails').item.json.kind }) }}",
          "options": {"timeout": 30000}}, credentials=API_CRED, **RETRY),
    node(6, "Reminder Failed (will retry at next run)", "n8n-nodes-base.code", 2, (896, 300),
         {"jsCode": "// Not acknowledged => the next schedule run offers this staff member again. Nothing is lost, nothing is sent twice.\n"
                    "console.error('[GROWWEX] follow-up reminder e-mail failed for ' + $('Build Reminder E-mails').item.json.ack_key);\nreturn $input.all();"}),
], "connections": conn(**{
    "Schedule 09:00 and 15:00 IST": [["Get Due Follow-ups"]], "Get Due Follow-ups": [["Build Reminder E-mails"]],
    "Build Reminder E-mails": [["Send Reminder (Gmail)"]], "Send Reminder (Gmail)": [["Mark Reminder Sent"], ["Reminder Failed (will retry at next run)"]]}),
 "settings": {"executionOrder": "v1", "timezone": "Asia/Kolkata", "saveDataErrorExecution": "all"}}
write("growwex_followup_reminders.json", rem)

# =============================================================== 3. sync health
HEALTH_CODE = ESC + r"""
const d = $input.first().json;
if (!d || d.ok !== true) throw new Error('sync-health returned an error: ' + JSON.stringify(d).slice(0, 300));
const rows = (d.sample || []).map((r) => `<tr><td style="padding:6px;border-bottom:1px solid #eee;">${esc(r.lead_reference_id)}</td><td style="padding:6px;border-bottom:1px solid #eee;">${esc(r.attempts)}</td><td style="padding:6px;border-bottom:1px solid #eee;">${esc(r.last_error)}</td></tr>`).join('');
return [{ json: { ack_key: d.ack_key, kind: d.kind, subject: `CRM -> Google Sheets sync needs attention (${d.failed} failed, ${d.stuck_pending} stuck)`,
  html: `<div style="font-family:Arial,Helvetica,sans-serif;max-width:640px;"><p><strong>${d.failed}</strong> lead sync event(s) have FAILED and <strong>${d.stuck_pending}</strong> are stuck pending.</p><p>Open CRM &gt; Operations to retry them, and check that the Lead Sync workflow is active.</p>${rows ? `<table style="width:100%;border-collapse:collapse;font-size:13px;"><tr style="background:#f3f4f6;text-align:left;"><th style="padding:6px;">Lead</th><th style="padding:6px;">Attempts</th><th style="padding:6px;">Last error</th></tr>${rows}</table>` : ''}</div>` } }];"""
health = {"name": "Growwex - Sync Health Alert", "nodes": [
    node(1, "Every 30 minutes", "n8n-nodes-base.scheduleTrigger", 1.2, (0, 200), {"rule": {"interval": [{"field": "minutes", "minutesInterval": 30}]}}),
    node(2, "Get Sync Health", "n8n-nodes-base.httpRequest", 4.2, (224, 200),
         {"method": "GET", "url": CRM + "/api/automation/sync-health/", "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth", "options": {"timeout": 30000}},
         credentials=API_CRED, **RETRY),
    if_node(3, "Needs Alert?", (448, 200), "={{ $json.needs_alert }}", TRUE_OP),
    node(4, "Build Alert", "n8n-nodes-base.code", 2, (672, 120), {"jsCode": HEALTH_CODE}),
    node(5, "Send Alert (Gmail)", "n8n-nodes-base.gmail", 2.2, (896, 120),
         {"sendTo": ADMIN_MAIL, "subject": "={{ $json.subject }}", "message": "={{ $json.html }}", "options": {"appendAttribution": False}},
         credentials=GMAIL, **RETRY),
    node(6, "Mark Alert Sent", "n8n-nodes-base.httpRequest", 4.2, (1120, 120),
         {"method": "POST", "url": CRM + "/api/automation/ack/", "authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth",
          "sendBody": True, "specifyBody": "json",
          "jsonBody": "={{ JSON.stringify({ ack_key: $('Build Alert').first().json.ack_key, kind: $('Build Alert').first().json.kind }) }}", "options": {"timeout": 30000}},
         credentials=API_CRED, **RETRY),
], "connections": conn(**{
    "Every 30 minutes": [["Get Sync Health"]], "Get Sync Health": [["Needs Alert?"]], "Needs Alert?": [["Build Alert"], []],
    "Build Alert": [["Send Alert (Gmail)"]], "Send Alert (Gmail)": [["Mark Alert Sent"]]}),
 "settings": {"executionOrder": "v1", "timezone": "Asia/Kolkata", "saveDataErrorExecution": "all"}}
write("growwex_sync_health.json", health)

# =============================================================== 4. error notifier
ERR_CODE = ESC + r"""
// Storm control: the same workflow + node + message is e-mailed at most once per 15 minutes.
const e = $input.first().json;
const wf = (e.workflow && e.workflow.name) || 'unknown workflow';
const node = (e.execution && e.execution.lastNodeExecuted) || 'unknown node';
const msg = String((e.execution && e.execution.error && e.execution.error.message) || 'unknown error').slice(0, 600);
const key = wf + '|' + node + '|' + msg.slice(0, 120);
const st = $getWorkflowStaticData('global');
st.sent = st.sent || {};
const now = Date.now();
for (const k of Object.keys(st.sent)) if (now - st.sent[k] > 15 * 60 * 1000) delete st.sent[k];
if (st.sent[key]) return [{ json: { send: false } }];
st.sent[key] = now;
return [{ json: { send: true, subject: `n8n workflow failed: ${wf}`,
  html: `<div style="font-family:Arial,Helvetica,sans-serif;"><p><strong>${esc(wf)}</strong> failed at <strong>${esc(node)}</strong>.</p><p style="background:#fef2f2;padding:10px;border-radius:6px;">${esc(msg)}</p><p>Execution: ${esc((e.execution && e.execution.id) || '')}${e.execution && e.execution.url ? ' - <a href="' + esc(e.execution.url) + '">open</a>' : ''}</p></div>` } }];"""
err = {"name": "Growwex - Error Notifier", "nodes": [
    node(1, "Error Trigger", "n8n-nodes-base.errorTrigger", 1, (0, 200), {}),
    node(2, "Format & De-duplicate", "n8n-nodes-base.code", 2, (224, 200), {"jsCode": ERR_CODE}),
    if_node(3, "Send?", (448, 200), "={{ $json.send }}", TRUE_OP),
    node(4, "E-mail Admin", "n8n-nodes-base.gmail", 2.2, (672, 120),
         {"sendTo": ADMIN_MAIL, "subject": "={{ $json.subject }}", "message": "={{ $json.html }}", "options": {"appendAttribution": False}},
         credentials=GMAIL, **RETRY),
], "connections": conn(**{"Error Trigger": [["Format & De-duplicate"]], "Format & De-duplicate": [["Send?"]], "Send?": [["E-mail Admin"], []]}),
 "settings": {"executionOrder": "v1"}}
write("growwex_error_notifier.json", err)
