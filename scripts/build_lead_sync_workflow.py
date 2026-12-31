#!/usr/bin/env python3
"""
Derives the UPDATED lead-sync workflow from the ORIGINAL export, changing only what the upgrade needs.
Usage: build_lead_sync_workflow.py ORIGINAL.json OUT.json
Everything not listed here (credentials, webhook path, WhatsApp/Gmail nodes' ids, retry settings, Apps Script URL,
the colour secret) is carried over untouched so the existing automation keeps running.
"""
import copy, json, re, sys

src, out = sys.argv[1], sys.argv[2]
wf = json.load(open(src, encoding="utf-8"))
nodes = {n["name"]: n for n in wf["nodes"]}

def uid(i):
    return f"b2000001-0000-4000-8000-{i:012d}"

# ------------------------------------------------------------------ Normalize Payload
norm = nodes["Normalize Payload"]["parameters"]
code = norm["jsCode"]
code = code.replace("'interest','next_followup_date','contact_id','updated_at'];",
    "'interest','next_followup_date','contact_id','updated_at',\n"
    "  'amount','calling_on_behalf_of','requirement_category','requirement_category_key','sheet_tab',\n"
    "  'previous_sheet_tab','details'];")
assert "'details'];" in code
marker = "  // New-lead flag: explicit is_new_lead wins."
assert marker in code
sheet_block = r"""  // ---- Multi-tab Google Sheets (dynamic-requirements upgrade).
  // Older Django payloads (no sheet_tab / sheet_row) still work: they fall back to the "Loans" tab and the
  // legacy columns, so this workflow can be imported BEFORE the CRM is upgraded.
  body.amount = body.amount || body.loan_amount;
  body.calling_on_behalf_of = body.calling_on_behalf_of || body.bank_calling;
  const cleanTab = (t) => String(t || '').replace(/[:\\\/?*\[\]]/g, '-').replace(/\s+/g, ' ').trim().slice(0, 100);
  body.sheet_tab = cleanTab(body.sheet_tab) || 'Loans';
  body.previous_sheet_tab = cleanTab(body.previous_sheet_tab);
  if (body.previous_sheet_tab === body.sheet_tab) body.previous_sheet_tab = '';
  // A cell that starts with = + - @ could be run as a formula by Sheets: neutralise it with a leading apostrophe.
  const safeCell = (v) => {
    let s = (v === null || v === undefined) ? '' : String(v).replace(/\s+/g, ' ').trim().slice(0, 2000);
    if (/^[=@]/.test(s)) return "'" + s;
    // + or - is only safe when the WHOLE value is a plain number / phone number (digits, spaces, ( ) . , -)
    if (/^[+\-]/.test(s) && !/^[+\-]?\d[\d\s().,\-]*$/.test(s)) return "'" + s;
    return s;
  };
  let row = raw.sheet_row;
  if (typeof row === 'string') { try { row = JSON.parse(row); } catch (e) { row = null; } }
  const sheetRow = {};
  if (row && typeof row === 'object' && !Array.isArray(row)) {
    for (const [k, v] of Object.entries(row).slice(0, 60)) {
      const key = String(k).replace(/\s+/g, ' ').trim().slice(0, 100);
      if (key) sheetRow[key] = safeCell(v);
    }
  } else {
    Object.assign(sheetRow, {
      'Date (DD/MM/YYYY)': safeCell(body.date), 'Full Name': safeCell(body.name), 'Contact No.': safeCell(body.contact_no),
      'Work Profile': safeCell(body.work_profile), 'Income': safeCell(body.income), 'Requirement': safeCell(body.requirement),
      'Amount': safeCell(body.amount), 'Calling On The Behalf Of': safeCell(body.calling_on_behalf_of),
      'Status': safeCell(body.status), 'Reference by': safeCell(body.reference_by), 'Assigned To': safeCell(body.assigned_to),
    });
  }
  sheetRow['Lead ID'] = body.lead_reference_id;   // the matching column is always the validated, upper-cased id

"""
code = code.replace(marker, sheet_block + marker, 1)
code = code.replace("return { json: { ...item.json, body, notify: { wa_params } } };",
                    "return { json: { ...item.json, body, sheet_row: sheetRow, notify: { wa_params } } };")
assert "sheet_row: sheetRow" in code
code = code.replace("// {{6}} Loan Requirement", "// {{6}} Requirement").replace("// {{7}} Requested Loan Amount", "// {{7}} Amount")
norm["jsCode"] = code

# ------------------------------------------------------------------ Google Sheets node -> dynamic tab, auto-mapped row
sheet = nodes["Append or update row in sheet"]["parameters"]
sheet["sheetName"] = {"__rl": True, "mode": "name",
                      "value": "={{ $('Normalize Payload').first().json.body.sheet_tab }}"}
sheet["columns"] = {"mappingMode": "autoMapInputData", "value": None, "matchingColumns": ["Lead ID"], "schema": []}
sheet["options"] = {"handlingExtraData": "ignoreIt"}

prepare = {
    "parameters": {"jsCode": "// One item whose keys are the Google-Sheet column headers (built by Django, validated in Normalize Payload).\n"
                             "// Headers that do not exist on the target tab are ignored (handlingExtraData=ignoreIt), so an admin-added\n"
                             "// field can never break the sync.\nreturn [{ json: $('Normalize Payload').first().json.sheet_row }];"},
    "id": uid(1), "name": "Prepare Sheet Row", "type": "n8n-nodes-base.code", "typeVersion": 2, "position": [0, 0]}

# ------------------------------------------------------------------ Apps Script calls carry the tab
colour = nodes["Colour Row (Apps Script)"]["parameters"]
old = "status: $('Normalize Payload').first().json.body.status })"
assert old in colour["jsonBody"]
colour["jsonBody"] = colour["jsonBody"].replace(old, "status: $('Normalize Payload').first().json.body.status, sheet_tab: $('Normalize Payload').first().json.body.sheet_tab })")

script_url = colour["url"]
secret_match = re.search(r"secret: '([^']+)'", colour["jsonBody"])
secret_expr = secret_match.group(0)    # exactly what the original used (kept so nothing breaks)

moved = {
    "parameters": {"conditions": {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "strict", "version": 1},
        "conditions": [{"id": uid(2) + "-c", "leftValue": "={{ $('Normalize Payload').first().json.body.previous_sheet_tab }}",
                        "rightValue": "", "operator": {"type": "string", "operation": "notEmpty", "singleValue": True}}],
        "combinator": "and"}, "options": {}},
    "id": uid(2), "name": "Moved Tabs?", "type": "n8n-nodes-base.if", "typeVersion": 2, "position": [0, 0]}

purge = {
    "parameters": {"method": "POST", "url": script_url, "sendHeaders": True,
        "headerParameters": {"parameters": [{"name": "Content-Type", "value": "application/json"}]},
        "sendBody": True, "specifyBody": "json",
        "jsonBody": "={{ JSON.stringify({ " + secret_expr + ", action: 'purge', lead_reference_id: $('Normalize Payload').first().json.body.lead_reference_id, sheet_tab: $('Normalize Payload').first().json.body.previous_sheet_tab, keep_tab: $('Normalize Payload').first().json.body.sheet_tab }) }}",
        "options": {"redirect": {"redirect": {"maxRedirects": 5}}, "timeout": 60000}},
    "id": uid(3), "name": "Remove Row From Old Tab", "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2, "position": [0, 0],
    "retryOnFail": True, "maxTries": 3, "waitBetweenTries": 3000, "onError": "continueErrorOutput"}

purge_ok = copy.deepcopy(nodes["Colour Applied?"]); purge_ok["id"] = uid(4); purge_ok["name"] = "Old Row Removed?"
purge_ok["parameters"]["conditions"]["conditions"][0]["id"] = uid(4) + "-c"

purge_fail = {
    "parameters": {"errorMessage": "={{ 'Row could not be removed from the previous tab (' + $('Normalize Payload').first().json.body.previous_sheet_tab + ') for ' + $('Normalize Payload').first().json.body.lead_reference_id + ': ' + ($json.error ? (($json.error.message) || JSON.stringify($json.error)) : 'unknown error') + ' - Django will retry; the new-tab row is idempotent.' }}"},
    "id": uid(5), "name": "Old Row Removal Failed (workflow error)", "type": "n8n-nodes-base.stopAndError", "typeVersion": 1, "position": [0, 0]}

dedupe = {
    "parameters": {"jsCode": "// Duplicate prevention: the 'new lead' WhatsApp/Gmail is sent once per Lead ID, even if Django re-delivers the\n"
                             "// event (retry after a timeout, re-sync). Memory lives in n8n workflow static data (production executions).\n"
                             "const n = $('Normalize Payload').first().json.body;\n"
                             "const st = $getWorkflowStaticData('global');\n"
                             "st.notified = st.notified || {};\n"
                             "const seen = !!st.notified[n.lead_reference_id];\n"
                             "return [{ json: { notify: !seen, duplicate_suppressed: n.is_new_lead === true && seen } }];"},
    "id": uid(6), "name": "Notification Dedupe", "type": "n8n-nodes-base.code", "typeVersion": 2, "position": [0, 0]}

is_new = nodes["Is New Lead?"]["parameters"]["conditions"]["conditions"][0]
is_new["leftValue"] = "={{ $('Normalize Payload').first().json.body.is_new_lead === true && $('Notification Dedupe').first().json.notify === true }}"

# ------------------------------------------------------------------ Build Response
nodes["Build Response"]["parameters"]["jsCode"] = r"""const n = $('Normalize Payload').first().json.body;
const dd = $('Notification Dedupe').first().json;
const isNew = n.is_new_lead === true && dd.notify === true;
const res = { ok: true, lead_id: n.lead_reference_id, sheet_tab: n.sheet_tab, sheet_synced: true, row_coloured: true, new_lead_notification: isNew };
if (n.previous_sheet_tab) res.moved_from = n.previous_sheet_tab;
if (dd.duplicate_suppressed) res.duplicate_notification_suppressed = true;
if (isNew) {
  let waFailed = false, waErr = '';
  try {
    const f = $('WhatsApp FAILED (logged)').first();
    if (f && f.json && f.json.whatsapp_failed) { waFailed = true; waErr = f.json.whatsapp_error; }
  } catch (e) { /* node not executed => WhatsApp succeeded */ }
  const g = $input.first().json || {};
  const gmailFailed = !!g.error;
  res.whatsapp_sent = !waFailed;
  res.gmail_sent = !gmailFailed;
  if (waFailed) res.whatsapp_error = waErr;
  if (gmailFailed) res.gmail_error = String((g.error && g.error.message) || g.error).slice(0, 500);
  // Remember the notification only if at least one channel really went out; keep the memory bounded.
  if (res.whatsapp_sent || res.gmail_sent) {
    const st = $getWorkflowStaticData('global');
    st.notified = st.notified || {};
    st.notified[n.lead_reference_id] = Date.now();
    const ids = Object.keys(st.notified);
    if (ids.length > 3000) ids.sort((a, b) => st.notified[a] - st.notified[b]).slice(0, ids.length - 2000).forEach((k) => delete st.notified[k]);
  }
}
return [{ json: res }];"""

# ------------------------------------------------------------------ WhatsApp text + Gmail labels
wa = nodes["Send WhatsApp (Jiju)"]["parameters"]
B = "$('Webhook1').item.json.body."
wa["textBody"] = wa["textBody"].replace("*Loan Requirement:* {{ " + B + "requirement }}",
    "*Category:* {{ " + B + "requirement_category || 'NA' }}\n*Requirement:* {{ " + B + "requirement }}")
wa["textBody"] = wa["textBody"].replace("*Requested Loan Amount:* {{ " + B + "loan_amount }}",
    "*Amount:* {{ " + B + "amount || " + B + "loan_amount }}\n*Calling On The Behalf Of:* {{ " + B + "calling_on_behalf_of || " + B + "bank_calling || 'NA' }}")
assert "*Amount:*" in wa["textBody"] and "*Category:*" in wa["textBody"]

gm = nodes["Send a message1"]["parameters"]
NP = "$('Normalize Payload').first().json.body."
gm["subject"] = gm["subject"].replace("| Loan: ₹{{ " + NP + "loan_amount }}", "| " + "{{ " + NP + "requirement }} | Amount: ₹{{ " + NP + "amount }}")
msg = gm["message"]
msg = msg.replace("💰 Loan Requirement", "💰 Requirement Details")
msg = msg.replace("Loan Amount", "Amount").replace("Bank Calling", "Calling On The Behalf Of")
msg = msg.replace(NP + "loan_amount", NP + "amount").replace(NP + "bank_calling", NP + "calling_on_behalf_of")
# HTML-escape every value we interpolate (customer-typed text must never become markup in the e-mail).
def esc(m):
    field = m.group(1)
    return ("{{ String(" + NP + field + ").replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;') }}")
msg = re.sub(r"\{\{ \$\('Normalize Payload'\)\.first\(\)\.json\.body\.([a-z_]+) \}\}", esc, msg)
row_tpl = ('      <tr>\n        <td style="padding:11px 8px;font-weight:bold;border-bottom:1px solid #eeeeee;">\n          %s\n        </td>\n'
           '        <td style="padding:11px 8px;border-bottom:1px solid #eeeeee;">\n          {{ String(' + NP + '%s || \'NA\').replace(/&/g,\'&amp;\').replace(/</g,\'&lt;\').replace(/>/g,\'&gt;\') }}\n        </td>\n      </tr>\n\n')
anchor = '      <tr>\n        <td style="padding:11px 8px;font-weight:bold;border-bottom:1px solid #eeeeee;">\n          Amount\n'
assert anchor in msg, "Gmail 'Amount' row not found"
msg = msg.replace(anchor, (row_tpl % ("Category", "requirement_category")) + (row_tpl % ("Details", "details")) + anchor, 1)
gm["message"] = msg

# ------------------------------------------------------------------ assemble nodes, positions, connections
new_nodes = [prepare, moved, purge, purge_ok, purge_fail, dedupe]
wf["nodes"] = [n for n in wf["nodes"]] + new_nodes
nodes.update({n["name"]: n for n in new_nodes})

layout = {
    "Webhook1": (0, 256), "Normalize Payload": (224, 256), "Prepare Sheet Row": (448, 256),
    "Append or update row in sheet": (672, 256), "Moved Tabs?": (896, 256),
    "Remove Row From Old Tab": (1120, 112), "Old Row Removed?": (1344, 112),
    "Old Row Removal Failed (workflow error)": (1568, 0),
    "Colour Row (Apps Script)": (1568, 256), "Colour Applied?": (1792, 256),
    "Colour Failed (workflow error)": (2016, 480), "Notification Dedupe": (2016, 272), "Is New Lead?": (2240, 272),
    "Send WhatsApp (Jiju)": (2464, 160), "WhatsApp FAILED (logged)": (2688, 208), "Send a message1": (2912, 160),
    "Build Response": (3136, 288), "Note - placeholders": (1568, -200), "Note - failure branches": (1792, 640),
}
for name, pos in layout.items():
    nodes[name]["position"] = list(pos)

def link(*targets):
    return {"main": [[{"node": t, "type": "main", "index": 0}] for t in targets]}
def link_multi(*outputs):
    return {"main": [[{"node": t, "type": "main", "index": 0} for t in out] for out in outputs]}

c = wf["connections"]
c["Normalize Payload"] = link("Prepare Sheet Row")
c["Prepare Sheet Row"] = link("Append or update row in sheet")
c["Append or update row in sheet"] = link("Moved Tabs?")
c["Moved Tabs?"] = link("Remove Row From Old Tab", "Colour Row (Apps Script)")
c["Remove Row From Old Tab"] = link("Old Row Removed?", "Old Row Removal Failed (workflow error)")
c["Old Row Removed?"] = link("Colour Row (Apps Script)", "Old Row Removal Failed (workflow error)")
c["Colour Applied?"] = link("Notification Dedupe", "Colour Failed (workflow error)")
c["Notification Dedupe"] = link("Is New Lead?")

# sticky notes
nodes["Note - failure branches"]["parameters"]["content"] = (
    "**Colour failure** -> stops the run with an error (Django gets a failure and retries).\n"
    "**Old-tab removal failure** (lead moved to another category) -> stops with an error; the retry is idempotent.\n"
    "**WhatsApp failure** -> logged, Gmail still sent. Sheet + colour are mandatory; notifications are secondary.\n"
    "**Duplicate notifications** are suppressed per Lead ID (Notification Dedupe).")
nodes["Note - placeholders"]["parameters"]["content"] = (
    "**BEFORE activating (upgrade)**\n"
    "1. Run `setupTabs()` in the Apps Script project (creates Loans/Insurance/Property/Investments/Credit Cards/Industrial & Business Planning tabs, renames Sheet1 to Loans, renames the two legacy headers) and redeploy the Web App.\n"
    "2. Google Sheets node: tab name is now dynamic (`sheet_tab`). Confirm the credential. If your n8n version lacks the option `handlingExtraData`, set 'Handling extra fields' to Ignore in the node.\n"
    "3. Settings > Error workflow: pick 'Growwex - Error Notifier'.\n"
    "4. Rotate the Apps Script SHARED_SECRET (it is stored in this JSON): update Code.gs and the two Apps Script HTTP nodes.")
nodes["Note - placeholders"]["parameters"]["height"] = 260

wf["name"] = "Kota Money Work Automation - Final Lead Sync"
json.dump(wf, open(out, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
print("wrote", out, len(wf["nodes"]), "nodes")
