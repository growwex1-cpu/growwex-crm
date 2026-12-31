/**
 * Kota Money CRM - Google Sheet row colouring (Apps Script web app)
 *
 * n8n calls this AFTER its Google Sheets "Append or Update Row" node.
 * The row is found by the permanent Lead ID (e.g. KM-1001) - never by row number -
 * and the WHOLE data row is coloured from the Status:
 *
 *   Approved   -> light green
 *   Rejected   -> light red
 *   Processing -> light yellow
 *   anything else (New, Documents Pending, blank, unknown ...) -> default / no fill
 *
 * The header row is never touched. Safe to call repeatedly (idempotent).
 *
 * MULTI-TAB UPGRADE: leads now live on one tab per category (Loans, Insurance, Property, Investments, Credit Cards,
 * Industrial & Business Planning). n8n sends "sheet_tab" with each call; without it the script behaves exactly as before
 * (CONFIG.SHEET_NAME / first tab), so an old workflow keeps working. Extra actions:
 *   action "purge"  - remove a lead's row from ITS PREVIOUS tab after the lead moved category (never deletes the only copy:
 *                     n8n passes keep_tab and the row must already exist there)
 *   setupTabs()     - run ONCE from the editor: creates the six tabs, renames "Sheet1" to "Loans", renames the legacy
 *                     headers (Loan Amount -> Amount, Bank Calling -> Calling On The Behalf Of), adds Category + Details.
 *                     Idempotent, never deletes or rewrites data rows.
 *
 * Setup: see docs/n8n_sheet_row_colour_setup.md
 *   Script property required : WEBHOOK_SECRET   (same value n8n sends as "secret")
 *   Script property optional : SPREADSHEET_ID   (only if this script is NOT bound to the Sheet)
 */

var CONFIG = {
  SHEET_NAME: '',               // '' = first tab. Otherwise the exact tab name n8n writes to.
  HEADER_ROW: 1,                // data starts on the row after this one
  LEAD_ID_HEADER: 'Lead ID',    // header text of the Lead ID column (found by name, not position)
  STATUS_HEADER: 'Status',      // header text of the Status column (only used if n8n sends no status)
  TABS: ['Loans', 'Insurance', 'Property', 'Investments', 'Credit Cards', 'Industrial & Business Planning'],
  LEGACY_TAB_NAMES: ['Sheet1'],  // the pre-upgrade single tab; setupTabs() renames it to TABS[0]
  HEADERS: ['Lead ID', 'Date (DD/MM/YYYY)', 'Full Name', 'Contact No.', 'Work Profile', 'Income', 'Requirement',
            'Amount', 'Calling On The Behalf Of', 'Status', 'Reference by', 'Assigned To', 'Category', 'Details'],
  HEADER_RENAMES: { 'loan amount': 'Amount', 'bank calling': 'Calling On The Behalf Of' },
  COLOURS: {                    // keys are lower-case, single-spaced status text
    'approved':   '#D9EAD3',    // light green
    'rejected':   '#F4CCCC',    // light red
    'processing': '#FFF2CC'     // light yellow
  }
  // Text colour is never changed; these pastel fills keep black text readable.
};

/* ------------------------------------------------------------------ web app */

function doPost(e) {
  var lock = LockService.getScriptLock();
  try {
    var body = parseBody_(e);
    checkSecret_(body.secret);
    lock.waitLock(30000);                       // one colouring job at a time
    if (body.action === 'purge') return json_(purgeLeadRow_(body.lead_reference_id, body.sheet_tab, body.keep_tab));
    return json_(colourLeadRow_(body.lead_reference_id, body.status, body.sheet_tab));
  } catch (err) {
    return json_({ ok: false, error: String((err && err.message) || err) });
  } finally {
    try { lock.releaseLock(); } catch (ignore) {}
  }
}

/** Opening the /exec URL in a browser just proves the deployment is alive. */
function doGet() {
  return json_({ ok: true, service: 'Kota Money row colouring', use: 'POST' });
}

/* -------------------------------------------------------------- core logic */

function colourLeadRow_(leadId, status, tabName) {
  leadId = normaliseId_(leadId);
  if (!leadId) throw new Error('lead_reference_id is missing.');

  var sheet = getSheet_(tabName);
  var lastCol = sheet.getLastColumn();
  var lastRow = sheet.getLastRow();
  var headers = sheet.getRange(CONFIG.HEADER_ROW, 1, 1, lastCol).getDisplayValues()[0];
  var idCol = findHeader_(headers, CONFIG.LEAD_ID_HEADER);
  if (!idCol) throw new Error('Header "' + CONFIG.LEAD_ID_HEADER + '" not found in row ' + CONFIG.HEADER_ROW + '.');

  var firstData = CONFIG.HEADER_ROW + 1;
  var rows = [];
  if (lastRow >= firstData) {
    var ids = sheet.getRange(firstData, idCol, lastRow - CONFIG.HEADER_ROW, 1).getDisplayValues();
    for (var i = 0; i < ids.length; i++) {
      if (normaliseId_(ids[i][0]) === leadId) rows.push(firstData + i);   // exact match: KM-100 never matches KM-1001
    }
  }
  if (!rows.length) {
    return { ok: false, code: 'NOT_FOUND', error: 'Lead ID ' + leadId + ' is not in the Sheet' + (tabName ? ' tab "' + tabName + '"' : '') + ' (yet).' };
  }

  if (status === undefined || status === null || status === '') {      // fall back to the Sheet's own Status cell
    var statusCol = findHeader_(headers, CONFIG.STATUS_HEADER);
    status = statusCol ? sheet.getRange(rows[0], statusCol).getDisplayValue() : '';
  }
  var colour = colourFor_(status);

  rows.forEach(function (r) {
    sheet.getRange(r, 1, 1, lastCol).setBackground(colour);            // null = default (no fill)
  });

  return { ok: true, lead_id: leadId, sheet_tab: sheet.getName ? sheet.getName() : '', status: String(status || ''), colour: colour || 'none',
           rows_coloured: rows.length, duplicate_lead_id: rows.length > 1 };
}

/** Rows (1-based) whose Lead ID column equals leadId on this sheet; also returns the header row's values. */
function findLeadRows_(sheet, leadId) {
  var lastCol = sheet.getLastColumn(), lastRow = sheet.getLastRow();
  if (lastCol < 1) return { rows: [], idCol: 0, headers: [] };
  var headers = sheet.getRange(CONFIG.HEADER_ROW, 1, 1, lastCol).getDisplayValues()[0];
  var idCol = findHeader_(headers, CONFIG.LEAD_ID_HEADER);
  var rows = [], firstData = CONFIG.HEADER_ROW + 1;
  if (idCol && lastRow >= firstData) {
    var ids = sheet.getRange(firstData, idCol, lastRow - CONFIG.HEADER_ROW, 1).getDisplayValues();
    for (var i = 0; i < ids.length; i++) if (normaliseId_(ids[i][0]) === leadId) rows.push(firstData + i);
  }
  return { rows: rows, idCol: idCol, headers: headers };
}

/**
 * Remove a lead's row from the tab it LEFT (the lead changed category). Safety rules:
 *  - never touches the header row, never touches a different Lead ID (exact match);
 *  - if keep_tab is given the lead MUST already exist there (so the only copy can never be deleted);
 *  - a missing old tab / row is fine (nothing to remove) - the call is idempotent.
 */
function purgeLeadRow_(leadId, tabName, keepTab) {
  leadId = normaliseId_(leadId);
  if (!leadId) throw new Error('lead_reference_id is missing.');
  if (!tabName) throw new Error('sheet_tab (the tab to remove the row from) is missing.');
  if (keepTab && keepTab === tabName) return { ok: false, code: 'SAME_TAB', error: 'keep_tab and sheet_tab are the same tab.' };
  var ss = getSpreadsheet_();
  if (keepTab) {
    var keep = ss.getSheetByName(keepTab);
    if (!keep || !findLeadRows_(keep, leadId).rows.length) {
      return { ok: false, code: 'KEEP_COPY_MISSING', error: 'Lead ' + leadId + ' is not yet on tab "' + keepTab + '"; refusing to delete the other copy.' };
    }
  }
  var old = ss.getSheetByName(tabName);
  if (!old) return { ok: true, lead_id: leadId, sheet_tab: tabName, rows_removed: 0, note: 'old tab does not exist' };
  var found = findLeadRows_(old, leadId);
  for (var i = found.rows.length - 1; i >= 0; i--) old.deleteRow(found.rows[i]);   // bottom-up so row numbers stay valid
  return { ok: true, lead_id: leadId, sheet_tab: tabName, rows_removed: found.rows.length };
}

/** Status text -> hex colour, or null (= reset to default) for anything unknown. */
function colourFor_(status) {
  var key = String(status === undefined || status === null ? '' : status).toLowerCase().replace(/\s+/g, ' ').trim();
  return Object.prototype.hasOwnProperty.call(CONFIG.COLOURS, key) ? CONFIG.COLOURS[key] : null;
}

/* ---------------------------------------------- one-off / maintenance tools */

/** Recolour every data row of ONE sheet from its Status cell. Returns the number of rows. */
function recolourSheet_(sheet) {
  var lastCol = sheet.getLastColumn();
  var lastRow = sheet.getLastRow();
  var firstData = CONFIG.HEADER_ROW + 1;
  if (lastRow < firstData) return 0;
  var headers = sheet.getRange(CONFIG.HEADER_ROW, 1, 1, lastCol).getDisplayValues()[0];
  var statusCol = findHeader_(headers, CONFIG.STATUS_HEADER);
  if (!statusCol) throw new Error('Header "' + CONFIG.STATUS_HEADER + '" not found on "' + (sheet.getName ? sheet.getName() : 'sheet') + '".');
  var statuses = sheet.getRange(firstData, statusCol, lastRow - CONFIG.HEADER_ROW, 1).getDisplayValues();
  var backgrounds = statuses.map(function (s) {
    var c = colourFor_(s[0]), row = [];
    for (var i = 0; i < lastCol; i++) row.push(c);
    return row;
  });
  sheet.getRange(firstData, 1, backgrounds.length, lastCol).setBackgrounds(backgrounds);
  return backgrounds.length;
}

/** Recolour EVERY data row on EVERY lead tab (existing rows, or after editing CONFIG.COLOURS). */
function recolourAllRows() {
  var ss = getSpreadsheet_(), total = 0, any = false;
  CONFIG.TABS.forEach(function (name) {
    var sh = ss.getSheetByName(name);
    if (sh) { any = true; total += recolourSheet_(sh); }
  });
  if (!any) total = recolourSheet_(getSheet_());     // pre-upgrade spreadsheet: single tab
  return total;
}

/**
 * ONE-OFF (run from the Apps Script editor, then redeploy). Idempotent; never deletes or rewrites a data row.
 *  1. Renames the old "Sheet1" tab to "Loans" (existing rows stay exactly where they are).
 *  2. Creates any of the six lead tabs that do not exist, with the standard header row.
 *  3. On every lead tab: renames Loan Amount -> Amount and Bank Calling -> Calling On The Behalf Of, appends the
 *     missing Category / Details headers on the right, bolds + freezes the header row.
 * Returns a log array (also written to the execution log).
 */
function setupTabs() {
  var ss = getSpreadsheet_(), log = [];
  if (!ss.getSheetByName(CONFIG.TABS[0])) {
    for (var i = 0; i < CONFIG.LEGACY_TAB_NAMES.length; i++) {
      var legacy = ss.getSheetByName(CONFIG.LEGACY_TAB_NAMES[i]);
      if (legacy) { legacy.setName(CONFIG.TABS[0]); log.push('Renamed "' + CONFIG.LEGACY_TAB_NAMES[i] + '" to "' + CONFIG.TABS[0] + '"'); break; }
    }
  }
  CONFIG.TABS.forEach(function (name) {
    var sh = ss.getSheetByName(name);
    if (!sh) { sh = ss.insertSheet(name); log.push('Created tab "' + name + '"'); }
    var lastCol = Math.max(sh.getLastColumn(), 0);
    var headers = lastCol ? sh.getRange(CONFIG.HEADER_ROW, 1, 1, lastCol).getValues()[0].map(String) : [];
    if (!headers.some(function (h) { return String(h).trim() !== ''; })) {
      sh.getRange(CONFIG.HEADER_ROW, 1, 1, CONFIG.HEADERS.length).setValues([CONFIG.HEADERS]);
      headers = CONFIG.HEADERS.slice();
      log.push('Wrote header row on "' + name + '"');
    } else {
      var changed = false;
      headers = headers.map(function (h) {
        var key = String(h).toLowerCase().replace(/\s+/g, ' ').trim();
        if (Object.prototype.hasOwnProperty.call(CONFIG.HEADER_RENAMES, key)) { changed = true; return CONFIG.HEADER_RENAMES[key]; }
        return h;
      });
      CONFIG.HEADERS.forEach(function (want) { if (!findHeader_(headers, want)) { headers.push(want); changed = true; } });
      if (changed) { sh.getRange(CONFIG.HEADER_ROW, 1, 1, headers.length).setValues([headers]); log.push('Updated headers on "' + name + '"'); }
    }
    sh.getRange(CONFIG.HEADER_ROW, 1, 1, headers.length).setFontWeight('bold');
    sh.setFrozenRows(CONFIG.HEADER_ROW);
  });
  if (!log.length) log.push('Nothing to do - already set up.');
  log.forEach(function (l) { console.log(l); });
  return log;
}

function onOpen() {
  try {
    SpreadsheetApp.getUi().createMenu('Kota Money')
      .addItem('Recolour all rows by Status', 'recolourAllRows')
      .addItem('Set up category tabs (one-off)', 'setupTabs').addToUi();
  } catch (ignore) {}   // standalone script: no UI
}

/* ----------------------------------------------------------------- helpers */

function getSpreadsheet_() {
  var id = PropertiesService.getScriptProperties().getProperty('SPREADSHEET_ID');
  var ss = id ? SpreadsheetApp.openById(id) : SpreadsheetApp.getActiveSpreadsheet();
  if (!ss) throw new Error('No spreadsheet: bind this script to the Sheet or set SPREADSHEET_ID.');
  return ss;
}

function getSheet_(tabName) {
  var ss = getSpreadsheet_();
  if (tabName) {                                    // multi-tab: the exact tab n8n wrote to; never silently another tab
    var named = ss.getSheetByName(String(tabName));
    if (!named) throw new Error('Sheet tab "' + tabName + '" not found.');
    return named;
  }
  var sheet = CONFIG.SHEET_NAME ? ss.getSheetByName(CONFIG.SHEET_NAME) : ss.getSheets()[0];
  if (!sheet) throw new Error('Sheet tab "' + CONFIG.SHEET_NAME + '" not found.');
  return sheet;
}

function findHeader_(headers, name) {
  var want = String(name).toLowerCase().replace(/\s+/g, ' ').trim();
  for (var i = 0; i < headers.length; i++) {
    if (String(headers[i]).toLowerCase().replace(/\s+/g, ' ').trim() === want) return i + 1;
  }
  return 0;
}

function normaliseId_(v) { return String(v === undefined || v === null ? '' : v).trim().toUpperCase(); }

function parseBody_(e) {
  if (!e || !e.postData || !e.postData.contents) throw new Error('Empty request body.');
  try { return JSON.parse(e.postData.contents); } catch (x) { throw new Error('Body is not valid JSON.'); }
}

function checkSecret_(given) {
  var expected = PropertiesService.getScriptProperties().getProperty('WEBHOOK_SECRET');
  if (!expected) throw new Error('WEBHOOK_SECRET is not set in Script properties.');   // fail closed
  if (String(given || '') !== expected) throw new Error('Unauthorized.');
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
