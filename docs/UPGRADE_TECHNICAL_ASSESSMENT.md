# Growwex CRM upgrade - technical assessment and change log

Source files inspected: `Growwex_CRM_BI_REPORTS_phase03_r4_OPS_PHASE01.zip` (Django project, migrations 0001-0027),
`Kota Money Work Automation - Final Lead Sync (11).json`, `WhatsApp Delivery Status (Growwex gateway).json`,
and the Kota Broker "Our Services" flyer (www.kotabroker.com).

## 1. What already existed (kept, not replaced)

| Area | Existing | Decision |
|---|---|---|
| Lead model | `requirement` free text, `loan_amount`, `bank_calling`, status, assignment, history | Kept. Columns untouched; labels changed only |
| Lead -> Sheets sync | Durable queue (`LeadSyncEvent`), idempotent per Lead ID, retries, circuit breaker, payload hash | Kept. Payload extended **additively** |
| n8n Lead Sync workflow | Webhook > Normalize > Sheets append/update (match `Lead ID`) > Apps Script row colour > WhatsApp + Gmail for new leads | Kept; 6 nodes added, 5 changed (section 4) |
| Row colours | Apps Script: Approved green, Rejected red, Processing yellow | Preserved and made tab-aware |
| RBAC | Permission catalogue + roles + `can_manage_user` | Reused; 2 permissions added |
| Forgot password | Django built-in view, console/SMTP e-mail, no n8n | Replaced (as requested) keeping URL names |
| WhatsApp Delivery Status workflow | Meta webhook + gateway webhook, extract statuses/messages | **Unchanged** - none of its mappings use the renamed fields |
| Responsive | Existing audit docs, `responsive_tables.js`, dashboard CSS | Extended, not rewritten |

## 2. Findings worth knowing
1. **The Apps Script shared secret is hard-coded inside the Lead Sync workflow JSON.** Preserved so nothing breaks; **rotate it** (it is also stored as a Script property).
2. The WhatsApp node sends free-form text, so it only reaches people inside Meta's 24-hour window; approved templates are needed for cold messages (unchanged, out of scope).
3. `staticfiles/` in the ZIP was already stale versus `static/`; run `collectstatic` on deploy.
4. Hindi flyer headings were transcribed by reading the photo; have a Hindi speaker glance at the seeded Hindi names.
5. Sheet tab names cannot contain `/`, so "Industrial/Business Planning" is the category name and **"Industrial & Business Planning"** is the tab.

## 3. What changed

### Database (migrations 0028-0030, additive, reversible)
* New tables: `RequirementCategory`, `Requirement`, `RequirementField`, `AuthToken`, `AuthRequestLog`, `AutomationLog`.
* `Lead`: `requirement_category`, `requirement_ref`, `extra_data`, `sheet_tab`, `create_token` (all nullable/defaulted). `loan_amount`/`bank_calling` relabelled "Amount"/"Calling On The Behalf Of" (state-only, no SQL).
* `StaffProfile`: `email_verified`, `email_verified_at`.
* 0029 seeds the flyer (6 categories, 44 requirements, 50 conditional fields), links existing leads **only on exact name/unique alias match** (uses `update()`, so no sync events are queued), and does **not** verify any e-mail address (ownership of existing addresses was never established).
* 0030: permission catalogue gains `requirements_manage` and `staff_credentials`.

### Application
* **Create/Edit Lead**: searchable requirement combobox (English + Hindi + aliases), conditional fields rendered from the catalogue, server-side validation of every answer, "Amount" required or optional per requirement, "Calling On The Behalf Of". Old API/clients posting a requirement *name* keep working. Old leads with unmatched free text stay editable unchanged.
* **Admin config**: Settings > Requirements (categories, requirements, fields, order, enable/disable, Sheet tab, optional own Sheet column per field). Disable instead of delete; answers keep a label snapshot.
* **Duplicate prevention**: one-time form token (double submit), same phone + same requirement in 72 h asks for confirmation (names only leads the user may see). `CRM_DUPLICATE_LEAD_GUARD=0` switches it off.
* **Forgot password**: 256-bit token, only a keyed hash stored, 30 min expiry, single use, newest request voids older, verified e-mail + active account only (nobody is auto-verified; use the owner's verification link, an admin attestation, or `manage.py verify_staff_emails`), identical response for every case, per-e-mail and per-IP hourly limits, signed webhook to n8n, "password changed" notice, sessions invalidated, audit log.
* **Staff credentials** (Staff > Login & e-mail, permission `staff_credentials`): change username/e-mail, mark verified or send verification mail, send reset mail (max 5/h), set password (signs the person out). Cannot touch accounts above your own level.
* **Automations**: `/api/automation/followups-due|sync-health|ack` (API-key, idempotent ledger).
* **Responsive**: dashboard date filters + Add New Lead on one row at <=640 px (down to 320 px), 2-column forms on tablet/desktop, 16 px inputs on phones, scrolling tables, safe-area padding.

### n8n (see `n8n_workflows/`)
| File | Status |
|---|---|
| `kota_money_lead_sync.updated.json` | Updated. Added: Prepare Sheet Row, Moved Tabs?, Remove Row From Old Tab, Old Row Removed?, Old Row Removal Failed, Notification Dedupe. Changed: Normalize Payload, Sheets node (dynamic tab, auto-map on `Lead ID`), Colour call (+tab), WhatsApp/Gmail text (+Category, Amount, Calling On The Behalf Of, HTML-escaped). Credentials, webhook path/id, Apps Script URL, retry settings: identical to the original (verified by test). Old Django payloads still work. |
| `growwex_auth_email.json` | New: signed webhook > validate > Gmail; keeps no execution data |
| `growwex_followup_reminders.json` | New: 09:00 + 15:00 IST, ack-after-send |
| `growwex_sync_health.json` | New: every 30 min, alert once per failure state |
| `growwex_error_notifier.json` | New: de-duplicated error e-mails |
| WhatsApp Delivery Status | Unchanged |

### Google Apps Script (`google_sheets_row_colour/Code.gs`)
Tab-aware colouring (no tab = old behaviour), `purge` action (never deletes the only copy), `setupTabs()` one-off (renames Sheet1 to Loans, creates the other five tabs, renames the two legacy headers, appends Category + Details; idempotent, never touches data rows).

## 4. Backward compatibility guarantees
* Payload keys `loan_amount`, `bank_calling`, `requirement`, ... still sent; `amount`, `calling_on_behalf_of`, `sheet_tab`, `sheet_row`... are additions.
* The updated workflow accepts old payloads (falls back to tab `Loans` and legacy columns).
* The old colour call (no `sheet_tab`) still works.
* `makemigrations`-style state kept consistent by hand (see limits below).

## 5. Known limits (honest)
* Not run: the Django suites (101 new tests), the migrations, the rendered pages, a browser, or real n8n/Google/Gmail. See `docs/test_reports/`.
* The n8n Google Sheets option `handlingExtraData` and the `crypto` module in Code nodes depend on your n8n version/hosting; the workflow notes say what to switch if absent.
* Rows already in the Sheet for leads whose requirement did not match the catalogue stay on the Loans tab.
