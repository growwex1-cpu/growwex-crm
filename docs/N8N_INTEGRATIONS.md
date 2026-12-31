# n8n Automation: multiple webhooks (Settings → Integrations)

Admins manage every n8n workflow webhook from **Settings → Integrations → n8n Automation**. Each workflow has its own
URL, on/off switch, Test Connection button, Connection Status, Last Successful Execution and Last Error.

## How each automation connects

| Workflow (key) | Used by | URL comes from (first that is set) |
|---|---|---|
| Lead Sync (`lead_sync`) | `lead_sync.py` → `n8n_integration.post_payload` (queue, retries, circuit breaker unchanged) | saved URL → previous admin setting → `N8N_LEAD_WEBHOOK_URL` |
| Password Reset Email (`password_reset_email`) | `auth_tokens._post_signed` for `password_reset` and `password_changed` | saved URL → `N8N_AUTH_EMAIL_WEBHOOK_URL`. **Never** the Lead Sync URL |
| Staff Welcome Email (`staff_welcome_email`) | `auth_tokens._post_signed` for `verify_email` (and `verify_staff_emails --send`) | saved URL → `N8N_AUTH_EMAIL_WEBHOOK_URL` (so verification mails keep working exactly as before) |
| Follow-up Reminders, WhatsApp Automation, Contact Sync, Bulk WhatsApp Campaigns, Custom 1–3 and any workflow you add | `webhooks.send(key, event, payload)` | saved URL only |

Django still creates and validates the password-reset token; n8n only delivers the e-mail.
Disabled workflows get **no** request. A workflow with no URL gives a clear "not configured" error (never silent success).

Not wired to Django code today (honest scope): Follow-up Reminders is pulled *by* n8n from `/api/automation/...`; WhatsApp
runs inside the Lead Sync workflow; Contact Sync and Bulk WhatsApp have no Django sender yet. Their cards store the URL, status
and enable switch, and code can use them by calling `webhooks.send("followup_reminders", "my_event", {...})`.

## Add a new n8n workflow (no code change)
1. In n8n create a Webhook node (POST) and activate the workflow. Copy the **Production** URL (https).
2. CRM → Settings → Integrations → **Add New Workflow**. Enter name, (optional) key, URL, description → Add.
3. **Add the test-event guard** to the n8n workflow (below), then click **Test Connection**.
4. Code calls it with `webhooks.send("<key>", "<event>", {...})`.

## Test Connection and the test-event guard
The button sends `{"event": "webhook_test", "test": true, "dry_run": true, "workflow_key": ...}` with header `X-Growwex-Test: 1`
and no customer data. It never follows redirects and never touches the circuit breaker. Make every workflow answer it with 200
and stop: import `docs/n8n/webhook_test_event_guard.json` (2 nodes) right after the Webhook node.
Until a workflow has the guard: Lead Sync answers HTTP 500 (its Normalize node refuses a payload without a Lead ID, so no sheet
row, e-mail or WhatsApp happens) and the auth e-mail workflow answers HTTP 400 "unknown event" (no e-mail). Both show as "Failing"
although reachable; the message says so. For the **auth e-mail** workflow the guard must go after its signature check.

## Security
* Only roles holding **Change settings** (admins) can see or change this; other staff get 403. All actions are POST + CSRF.
* URLs are stored in the database, shown masked (`host/webhook/••••••••`), never rendered in HTML/JS, audit entries, logs or errors.
* Validation: https only (http only with DEBUG), no credentials, no localhost/private/link-local/internal names or IPs; Test
  Connection also refuses hosts whose DNS resolves to a private address.
* Stored errors are redacted (`webhook_urls.redact_text`). **Change:** Lead Sync errors saved on a Lead previously contained the
  request URL (secret path); they are now redacted.
* The context processor no longer exposes `N8N_LEAD_WEBHOOK_URL` to every template.

## Render
No new variables are required. Existing ones keep working as fallbacks:
`N8N_LEAD_WEBHOOK_URL`, `N8N_LEAD_UPDATE_WEBHOOK_URL` (edits-only route, still env-only), `N8N_AUTH_EMAIL_WEBHOOK_URL`,
`N8N_WEBHOOK_KEY`, `N8N_WEBHOOK_SECRET` (shared by both e-mail workflows), `N8N_API_KEY`. Saved URLs live in PostgreSQL, so they
survive deploys. `build.sh` already runs `migrate`.

## Migrations (additive)
* `0031_webhook_config`: creates table `crm_webhookconfig`. Nothing else is altered.
* `0032_seed_webhook_configs`: inserts the ten standard rows (idempotent). Lead Sync takes the URL/enabled flag the admin saved
  before (`Setting n8n_webhook_url` / `n8n_enabled`); env vars are not copied. Those Setting rows stay, and saving Lead Sync in
  the new screen keeps them in step, so rolling back the code loses nothing.
Reverse: `python manage.py migrate crm 0030`.

## Tests
`python manage.py test crm.tests_webhook_integrations --settings=kota_money.settings_test`
`python -m unittest discover -s tests_standalone -v` (no Django needed)
