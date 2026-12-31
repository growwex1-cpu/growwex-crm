# Growwex Engage AI — Phase 03: WhatsApp Cloud API integration (implementation report, rev 4: real n8n workflow audit and compatibility)

## 0. Status: read first
Built in the claude.ai chat sandbox: **no Django, no network, no Meta account.** Therefore:
- **Actually executed and passed:** 43 Django-free unit tests (`python -m unittest engage.tests_whatsapp_pure`): encryption,
  signature/handshake, validators, Graph client (retries, timeouts, error handling, no token leakage), webhook parser.
  Running them found and fixed one real bug (a rate-limit error gave the wrong hint).
- **Also executed:** Python compile of everything, Node syntax check of the JS, template tag balance, Chromium layout QA of
  the settings page and dashboard through a **Jinja2 stand-in renderer with sample data** (not Django, not real).
- **NOT executed:** `manage.py check`, `makemigrations --check` (the hand-written migration is the highest-risk item to
  verify), the 1,074 existing tests, Phase 01/02 tests, and the new Django suite `engage/tests_whatsapp.py`
  (76 tests, plus the 25-test fan-out suite). **No real call to Meta was ever made.** The Graph API version was **not** verified against Meta's
  current documentation (no network). The repo contains no earlier Meta configuration and no "v23.0" string, so I could not
  inspect it; v23.0 is only the default you told me about. Test connection will reveal a rejected version.
Run `scripts\\verify_phase01.ps1` (now also installs `cryptography`), then the Phase 03 setup guide.

## 0c. Rev 4: audit of your two real n8n workflows and n8n compatibility
**Full detail, exact configuration, trust boundary, token-rotation plan, staged migration and rollback: `docs/N8N_WHATSAPP_INTEGRATION.md`.**
**Audit result (read from your real exports; neither live workflow was modified; no secret copied into the project):**
- `WhatsApp Delivery Status` uses a generic Webhook node (`whatsapp-webhook`, GET+POST, no authentication), so there is **no WhatsApp Trigger
  re-registration risk**. It acknowledges before processing and is **output-only** (Code nodes viewed in Executions; no credentials or sinks),
  so duplicates and forged events cannot message customers.
- Confirmed gaps, by **executing the workflow's real Code-node JavaScript** with mocked payloads: a payload with statuses **and** messages
  processes only the statuses (messages dropped); n8n has no duplicate protection; no `X-Hub-Signature-256` check; a hard-coded verify token
  in `Classify Request` (rotation plan in the guide); execution history will contain the forwarded headers.
- `Final Lead Sync` is unrelated to Meta's webhook (CRM to n8n lead flow plus outbound WhatsApp via n8n's WhatsApp node) and is untouched.
**Added in Growwex:** gateway authentication token (`WHATSAPP_N8N_GATEWAY_TOKEN`, header `X-Growwex-Gateway-Token`, required before cutover, never
logged/displayed, https only, never sent to redirects); dispatcher heartbeat + stale-scheduler warning; idempotency-ledger pruning (n8n-sent
message statuses are parked as unmatched and would otherwise grow forever); `scripts/make_n8n_gateway_patch.py` (+ two generated import-ready
copies under `n8n_patch/`: second Header-Auth trigger `whatsapp-gateway` into the same `Classify Request`, optional both-branches routing fix,
verify token replaced by a placeholder, original trigger left intact for rollback); `scripts/n8n_workflow_harness.js`; redacted fixture
`docs/n8n/whatsapp_delivery_status.redacted.json`; contract tests.
**Executed here (82 Django-free tests, all pass):** unit + forwarder tests (real local HTTP receiver, now including gateway token on the wire and
no leak in errors) and 14 contract tests that run the real workflow logic (GET verification valid/invalid, incoming message, sent, delivered, read,
failed, forwarded request shape, duplicate, mixed payload, patched copy leaves single-type behaviour identical and code nodes unchanged except the
token placeholder).
**Written, NOT executed (no Django):** 62 Django tests (gateway 47 + n8n matrix 15, covering the same scenarios through the real gateway) and the Phase 03 suite.
**Externally unverified:** import of the patched copy into n8n and Header Auth enforcement there, the real n8n production URL (not guessed; must be
copied from the node), Meta callback switch, Render cron, end-to-end fan-out. **No staging run has happened; no production cutover or real n8n
delivery is claimed.**

## 0b. Rev 3: critical outbox safety fix (confirmed risk, fixed before any cutover)
**Defect:** `gateway.ingest()` created the n8n outbox row only when the forward URL was valid at arrival. An event received while the URL
was missing/invalid had a raw record but no outbox row; Meta's later retry was treated as a duplicate and never got one, so n8n could
silently miss it.
**Fix (details in `docs/WHATSAPP_WEBHOOK_FANOUT.md` section 0):** raw event + outbox row are now created in one transaction for every
authentic non-looped event, independent of the URL; rows wait as `pending` (no attempts consumed, never marked delivered) until a valid
URL exists and the dispatcher delivers them (original bytes + signature); duplicates idempotently re-check the row (unique `(event,
target)` kept); a repair pass backfills rows missing from earlier builds; looped requests get no row; `WHATSAPP_FORWARDING=off` is the
only opt-out and writes `skipped` rows so old events are never resurrected; pending/failed/unconfirmed deliveries are never pruned.
**Verification gate:** Meta's first "Verify and save" is refused (403, plain explanation, nothing changes in Meta) unless the App Secret
is saved and forwarding is valid or explicitly off; re-verification of an already active webhook is allowed and events stay queued.
**UI:** states "Waiting for n8n forwarding configuration" / "Forward URL rejected" / Active / Off, cutover-readiness blockers with setup
instructions, queued count and oldest age, failed/unconfirmed table, deliver-now, retry, and DISCARD (confirmed, audited).
**Migration details:** none. Statuses are plain strings, so `engage/0002_webhook_fanout` is unchanged and no new migration exists.
**Behaviour notes:** with forwarding at its default (on) and no URL, raw events and outbox rows accumulate (pending) until you either
configure the URL or set `WHATSAPP_FORWARDING=off` (and optionally discard the queue); the settings page warns about this.
**Tests:** executed here, 61 Django-free tests pass (43 + 18 forwarder tests, including the new pure decision tests: queueing takes no URL
parameter, off is explicit-only, verification gate truth table). **Written but NOT executed (no Django):** 21 new Rev 3 regression tests
in `engage/tests_whatsapp_gateway.py` covering all nine scenarios you listed (event without URL; raw + outbox stored; Meta re-delivery;
duplicate creates no second row; URL configured later; dispatcher forwards the queued event; byte-identical body and original signature;
loop-protected events not forwarded; invalid URLs never lose events), plus transaction atomicity, repair, explicit off, retry state across a
config outage, inspectability, the verification gate and the new admin endpoints (46 tests in that file in total).
**Not production-ready.** Not yet run: Django checks, migration 0001/0002 verification, any Django test, any real staging fan-out test.

## 0a. Rev 2: webhook fan-out so the existing n8n integration is preserved
**New fact:** n8n already receives Meta's WhatsApp events (replies and sent/delivered/read/failed). Rev 1's single-consumer webhook
would have broken that if Meta's callback had been switched. Rev 2 adds a durable fan-out; **full design, flows, migration and rollback
are in `docs/WHATSAPP_WEBHOOK_FANOUT.md` (diagram: `docs/webhook_fanout_architecture.svg`).**
- **What I inspected:** the project documents only the CRM to n8n lead webhook. Nothing in the repo describes how Meta reaches n8n, so the
  n8n side is unverified and the items I need from you are listed in section 7 of that document (most importantly: WhatsApp Trigger node
  versus generic Webhook node, because the former may re-register Meta's callback on its own).
- **Decision:** Option B, Growwex is the gateway (verify signature, durably store, forward original bytes + original signature to n8n
  through a retrying outbox, process its own copy). Option A needs edits to the live n8n workflow (ruled out) and re-serialisation risk.
  Cost: Growwex uptime becomes a dependency of n8n's inbound events; an independent gateway is the long-term fix.
- **Behaviour change vs rev 1:** the webhook now commits the raw event first and answers 200 even if Growwex's own processing fails
  (it is retried from the stored bytes); 500 only if the durable store fails. Existing tests were updated accordingly.
- **Added:** migration `engage/0002_webhook_fanout` (2 new tables, hand-written, unverified by Django), `whatsapp/forwarder.py` (pure),
  `whatsapp/gateway.py`, management command `deliver_whatsapp_forwards`, retry endpoint, "Forwarding to n8n" settings card,
  `scripts/send_signed_test_event.py`, new env var `WHATSAPP_N8N_FORWARD_URL` (default off; Meta and n8n are untouched until you act).
- **Executed here:** 56 Django-free tests pass (43 earlier + 13 forwarder tests against a real local HTTP server acting as n8n:
  byte-identical body, original signature verifies at the receiver, same events/ids/timestamps on both sides, retry, unconfirmed,
  redirect, unreachable receiver, loop-URL refusal, back-off schedule).
- **NOT executed:** the Django gateway and its 25 Django fan-out tests, the updated Phase 03 Django tests, migration 0002,
  anything against real Meta or the real n8n. **I do not claim the fan-out works end to end.** Both destinations receiving events has only
  been shown at the byte level with a stand-in receiver; it must be proven in your environment (Stage 1 of the migration plan) before
  the Meta callback is changed. **Meta's callback has not been changed and must not be until then.**
- No n8n workflow was modified, no outbound n8n sending touched, no real message sent.

## 1. Audit result
No existing WhatsApp/Cloud API code or credentials in the project. WhatsApp appears only in comments about the external
n8n workflows (lead form to Gmail/Sheets/WhatsApp), which are untouched. Reused: `crm.services.log_audit`, `crm.models.normalize_phone`,
`Contact` (linked, never copied or created), the RBAC `engage_manage` permission, the Phase 02 provider registry.
Not reused: `BackgroundJob`/threads. Webhook processing is a few indexed DB writes, so it runs inline inside one transaction
(a failure returns 500 and rolls back, so Meta's retry reprocesses). No queue was introduced.

## 2. What was built
- `engage/whatsapp/crypto.py` Fernet (AES + HMAC) encryption, key from `ENGAGE_ENCRYPTION_KEY` (rotation supported), no fallback key.
- `signature.py` constant-time HMAC-SHA256 of the raw body (`X-Hub-Signature-256`) and the GET challenge handshake.
- `client.py` Graph client: timeouts (5s connect, 20s read), bounded retries, rate-limit handling with capped Retry-After,
  sanitised structured errors. **Sends are never retried after a read timeout or 5xx** (the message may already be sent; a
  retry could duplicate it); they are retried only on explicit rate-limit rejection or a failure to even connect.
- `parser.py` defensive payload parser; `validators.py` input validation; `service.py` config, secrets, connection check,
  guarded sending, 24-hour window, idempotent event processing; `views_whatsapp.py` settings + webhook;
  `dashboard_providers.py` real KPIs/chart; template `whatsapp_cloud_api.html`; copy-to-clipboard in `engage.js`.
- Module "WhatsApp Cloud API" is now AVAILABLE and **admin-only** (`engage_manage`), URL `/engage/whatsapp-cloud-api/`.
- Webhook URL: `/engage/webhook/whatsapp/` (CSRF-exempt, authenticated only by the HMAC signature).

## 3. Database (migration `engage/migrations/0001_initial.py`, hand-written, UNVERIFIED by Django)
Additive: four new tables, nothing existing touched; depends on `crm.0027`. Reverse drops only these tables.
| Table | Purpose / constraints |
|---|---|
| WhatsAppConfig | one row per workspace (`workspace_key` unique: the future-organisation seam; **not** tenant isolation). Secrets only as ciphertext + last 4 chars. |
| WhatsAppWebhookEvent | idempotency ledger, `dedupe_key` UNIQUE; parks status updates that arrive before the message id is known. No raw payloads stored. |
| WhatsAppMessage | `wamid` UNIQUE (nullable), indexes (direction, created_at) and (wa_id, direction, provider_at); FK to `crm.Contact` SET_NULL (link only). |
| WhatsAppApiError | last 50 sanitised API failures. |
Existing `makemigrations --check` tests will fail if the hand-written migration differs from the models in any detail; run it first.

## 4. Security summary
Secrets: encrypted at rest, optional env override, masked (last 4) in UI, never in HTML, JSON, logs, audit log, errors or
exceptions (tested); verify token generated server-side shown once with `Cache-Control: no-store`. Authorisation: every
settings/action endpoint is POST + CSRF + `engage_manage` server-side; members get 403 and the link is hidden. Webhook:
signature verified before parsing; unconfigured app secret rejects everything; malformed JSON 400; unknown objects/fields
acknowledged and ignored; 1 MB cap; duplicates ignored; other phone numbers ignored. Sending: single recipient, only to
admin-authorised numbers, only after a successful connection test, template must be APPROVED per Meta's template list
(fails closed), free text only inside the 24-hour window, 20 test sends/hour, no bulk, never to CRM contacts automatically.
Resilience: Meta being down yields a contained "Unavailable/Connection error" state; the CRM never calls Meta.

## 5. Dashboard
KPIs: Total, **Sent (new card; the KPI grid is now 3 columns, 9 cards)**, Delivered, Failed from `WhatsAppMessage`
(definitions in `dashboard_providers.py`); WhatsApp activity chart. States: Not connected (no credentials), live numbers with a
"Connection error" note when the last check failed, Restricted for non-admins, Unavailable if the data source fails.
Delivery-vs-failure and campaign charts remain Coming soon. No sample data anywhere.

## 6. Files
Added: `engage/models.py`, `engage/migrations/{__init__,0001_initial}.py`, `engage/whatsapp/*` (7 modules),
`engage/views_whatsapp.py`, `engage/tests_whatsapp.py`, `engage/tests_whatsapp_pure.py`, `templates/engage/whatsapp_cloud_api.html`,
`docs/WHATSAPP_CLOUD_API_SETUP.md`, `docs/engage_phase03.md`.
Modified: `engage/navigation.py` (Module.route; Cloud API available + admin-only), `engage/urls.py`, `engage/apps.py` (registers providers),
`engage/dashboard.py` (Sent KPI, NotConnected/Restricted, `bucketed_counts`, provider notes), `static/engage/css/engage.css`,
`static/engage/js/engage.js` (copy button), `requirements.txt` (+`cryptography>=42,<51`), `engage/tests.py` and
`engage/tests_dashboard.py` (updated for the new states). No CRM file, existing migration or permission changed.

## 7. Known limitations
Everything under section 0 "NOT executed". Only the `messages` webhook field is processed (not template status updates). Text
and templates only (no media sending; inbound non-text stores type only). The webhook ledger is not pruned automatically.
One WhatsApp number per workspace. Single-tenant. No bulk, inbox UI, template manager or reminders (later phases).
The Meta app has one callback URL: switching it to Growwex stops any n8n WhatsApp trigger using the same app.
`cryptography` is a new dependency. Test sends are admin-only and limited to authorised numbers by design.

## 8. Run locally
    pip install -r requirements.txt
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"   # set as ENGAGE_ENCRYPTION_KEY
    python -m unittest engage.tests_whatsapp_pure -v                  # Django-free, executed here
    python manage.py check --settings=kota_money.settings_test
    python manage.py makemigrations --check --dry-run --settings=kota_money.settings_test   # verifies the hand-written migration
    python manage.py test engage --settings=kota_money.settings_test
    python manage.py test --settings=kota_money.settings_test
    python manage.py migrate
Then follow `docs/WHATSAPP_CLOUD_API_SETUP.md`. Do not point a real Meta webhook at an environment until the tests pass.
