# Deployment guide - Growwex CRM upgrade

**Do this on a staging copy first.** Take a database backup before step 3.

## 0. Environment variables (new)
| Variable | Purpose |
|---|---|
| `PUBLIC_BASE_URL` | e.g. `https://crm.example.com` - used in e-mailed links (**required** for reset e-mails) |
| `N8N_AUTH_EMAIL_WEBHOOK_URL` | Production URL of the "Growwex - Auth E-mail" webhook |
| `N8N_WEBHOOK_KEY` | Value of the Header Auth credential on that webhook (header `X-Growwex-Key`) |
| `N8N_WEBHOOK_SECRET` | Long random string; also pasted into the workflow's Code node (`SIGNING_SECRET`) |
| `N8N_API_KEY` | Already exists; also used by the reminder / health workflows |
| optional | `CRM_DEFAULT_SHEET_TAB` (Loans), `CRM_DUPLICATE_LEAD_GUARD` (1), `CRM_DUPLICATE_LEAD_WINDOW_HOURS` (72), `PASSWORD_RESET_TOKEN_MINUTES` (30), `PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL` (1) |

## 1. Google Sheet / Apps Script (before the CRM)
1. Replace the Apps Script `Code.gs` with `google_sheets_row_colour/Code.gs`.
2. Run **`setupTabs()`** once from the editor (authorise). Check the log: Sheet1 renamed to `Loans`, five tabs created, headers renamed. **Deploy > Manage deployments > edit > New version** (keep the same URL).
3. Rotate `WEBHOOK_SECRET` (Script properties) and update it in the n8n Apps Script nodes.

## 2. n8n
1. Import `kota_money_lead_sync.updated.json` **over/next to** the current one. In the Google Sheets node confirm the credential; if your version lacks "handling extra fields", set it to *Ignore*. Test with the Sheets "Execute" on one lead.
2. Import the four new workflows. Create credentials: Header Auth "Growwex Auth E-mail Key" (= `N8N_WEBHOOK_KEY`), Header Auth "Growwex CRM API key" (header `X-N8N-API-KEY`, value = `N8N_API_KEY`). Edit the `CHANGE-ME` values (CRM URL; in the auth workflow Code node `ALLOWED_LINK_PREFIX`, `SIGNING_SECRET`).
3. In the Lead Sync workflow settings choose **Error workflow = Growwex - Error Notifier**. Activate everything.

## 3. CRM
```
pip install -r requirements.txt
python manage.py migrate            # 0028 schema, 0029 seed + backfill, 0030 permissions
python manage.py collectstatic --noinput
```
Restart the app. Optional cron (every 10 min): `python manage.py retry_auth_emails`.

### 3b. Verify staff e-mails (required before Forgot Password works for existing staff)
Migration 0029 does NOT mark any address verified. After deploying and configuring n8n:
```
python manage.py verify_staff_emails                 # list who is unverified (addresses masked)
python manage.py verify_staff_emails --send          # e-mails each owner a link; clicking proves ownership
python manage.py verify_staff_emails --attest user1  # only if you have independently confirmed an address
```
Or use Staff > Login & e-mail per person.

## 4. Smoke test (10 minutes)
1. Add New Lead > search "health" > pick Health Insurance > conditional fields appear > save. Row appears on tab **Insurance** with the right colour after you set Approved/Rejected/Processing.
2. Edit that lead to "Home Loan": row moves to **Loans**, old row removed.
3. Settings > Requirements: add a field, see it on the form straight away.
4. Login page > Forgot password with a verified e-mail: mail arrives, link works once, second use fails.
5. Staff > Login & e-mail: send a verification mail, change a username.
6. Phone-width browser: dashboard filters and **Add New Lead** on one line.

## 5. Rollback
* n8n: re-import the original workflow JSON (old Django payloads and new ones both work with the old flow except the tab routing).
* CRM: deploy the previous code. The migrations are additive; the old code ignores the new columns/tables. No data was rewritten (the only data change is the exact-match requirement link and the verified-e-mail flag).
