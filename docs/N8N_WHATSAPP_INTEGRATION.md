# n8n + Growwex WhatsApp integration: audit of your two workflows, trust boundary, exact setup

Inputs audited: `WhatsApp Delivery Status` (active) and `Kota Money Work Automation - Final Lead Sync` (active), both read from your real
exports. **Neither live workflow was modified.** Secrets found in the exports are not reproduced here or anywhere in the project.

## 1. Status at a glance
| | Items |
|---|---|
| **Implemented** | Growwex gateway (verify Meta signature, durable raw event + outbox in one transaction, retries, loop guard, readiness gate); **gateway authentication token** sent as `X-Growwex-Gateway-Token` on every forward, required before cutover, never logged or displayed; dispatcher heartbeat + "no scheduler" warning; idempotency-ledger pruning; settings diagnostics (pending / delivered / failed / unconfirmed); import-ready patched n8n workflow copies + generator script; redacted fixture; harness |
| **Locally tested (actually executed)** | 82 Django-free tests pass: 43 unit tests; 25 forwarder tests against a **real local HTTP server** standing in for n8n (byte-identical body, original signature verifies, gateway token on the wire, no token in errors, redirect not followed, retries, unconfirmed, loop-URL refusal, queue/readiness decisions); **14 contract tests that run your workflow's real Code-node JavaScript** with Node against mocked payloads (GET verification, incoming message, sent/delivered/read/failed, forwarded request shape, duplicate, mixed payload, patched copy) |
| **Written, NOT executed** (no Django here) | The Django gateway and its tests: 47 in `tests_whatsapp_gateway.py`, 15 in `tests_whatsapp_n8n_matrix.py` (GET verification, message, each status, mixed payload through the gateway, duplicate, retry, gateway auth, invalid signature, no token leaks, diagnostics), plus the Phase 03 suite. Migrations 0001/0002. |
| **Externally unverified** | Real n8n behaviour of the patched workflow (never imported into n8n; structure validated by script only); n8n Header Auth credential setup; n8n's production URL (not guessed); Meta callback switch; Render scheduler; end-to-end fan-out. **No staging test has been run; do not cut over until Stage 1 below passes.** |

## 2. Audit of `WhatsApp Delivery Status`
| # | Finding | Evidence | Consequence |
|---|---|---|---|
| 1 | One **generic Webhook node**, path `whatsapp-webhook`, `GET+POST`, response mode "Respond to Webhook", **no authentication** | workflow JSON | Confirms your description. There is **no WhatsApp Trigger node, so n8n will not re-register Meta's callback** on restart (this removes the risk I flagged earlier). |
| 2 | Replies `EVENT_RECEIVED` (200) **before** processing | `Respond OK (200)` precedes the extractors | n8n answers in milliseconds; Growwex's 15 s forward timeout is ample and "unconfirmed" outcomes should be rare. |
| 3 | The workflow is **output-only**: `Extract Statuses` and `Process Incoming Message` are Code nodes read in n8n's Executions view; no credentials, Sheets, HTTP, messaging or CRM write | no `credentials` block, no sink nodes | A duplicate or forged event only adds an execution entry; it cannot message a customer or change data. This is why the risk of duplicates and of the missing signature check is **low** here. |
| 4 | **Hard-coded Meta verify token** inside `Classify Request` (a 23-character string) | code | See section 5. |
| 5 | **No `X-Hub-Signature-256` check** (zero matches for signature handling) | whole file | Today anyone who learns the URL can post fake events. See section 4. |
| 6 | **Mixed payloads lose messages.** The IF node routes on `has_statuses` only, so a request that contains statuses *and* messages (also two entries, one of each) runs only `Extract Statuses` | **executed**: statuses extracted, messages `[]` | Pre-existing gap, independent of Growwex. Growwex processes both. Fixed in the patched copy (wire `Respond OK` to both extractors; each already filters its own type). |
| 7 | **No duplicate protection** in n8n | executed: the same payload yields output twice | Harmless (log-only). Growwex de-duplicates on its side. |
| 8 | Classification (verification / status / incoming message / other / unknown) works as designed; `other` payloads (for example `account_update`) produce no output | executed | Preserved unchanged. |
| 9 | Classification reads only the JSON `body` and `hub.*` query values, never headers | code | Extra headers added by the gateway are harmless; because the gateway forwards Meta's `Content-Type` and exact bytes, `body` parses identically to a direct Meta request (**executed**). |
| 10 | n8n **execution data will contain request headers**, including the gateway token and Meta's signature | n8n default (the export sets no execution-saving override) | Anyone with access to this workflow's executions can read the token. Accept for a log-only workflow, restrict n8n access, rotate if staff change. Optional future hardening: an HMAC-with-timestamp header instead of a static token. |

## 3. Audit of `Kota Money Work Automation - Final Lead Sync` (unchanged, out of scope)
Webhook `POST /kota-money-lead` (the CRM to n8n lead flow, response "when last node finishes"), Google Sheets, an Apps Script
colouring call, Gmail, and **outbound WhatsApp through n8n's own WhatsApp node** (operation *send*, free-text `textBody`, n8n credential `whatsAppApi`).
- The gateway does not touch it: it receives from the CRM, not from Meta, and sends outbound directly.
- Observation to check yourself: free-text sends are only deliverable inside the 24-hour window; the workflow already has a "WhatsApp FAILED (logged)" branch. Status events for these messages will now also reach Growwex, which records them as *unmatched* (it never invents message rows) and prunes them after `WHATSAPP_EVENT_LEDGER_DAYS` (default 30).
- Replies from your leads will be stored in Growwex (privacy note in the fan-out guide).
- The export contains an Apps Script URL and a Sheet ID: do not paste it into tickets or chats unredacted; it is not stored in the project.

## 4. Trust boundary and how forwarded requests are authenticated
**Before:** Meta posts straight to an unauthenticated n8n URL; secrecy of the URL is the only protection.
**After:** the trust boundary is the Growwex gateway.
1. Growwex verifies `X-Hub-Signature-256` = HMAC-SHA256(App Secret, **raw body**) in constant time; anything else gets 403 and is never stored or forwarded. Because the check is on the raw bytes, nothing is re-serialised.
2. Only then does it store the event and forward it, over https, with the **original body, `X-Hub-Signature-256`, `X-Hub-Signature`, `Content-Type` and `User-Agent`** preserved.
3. It adds **`X-Growwex-Gateway-Token`**: a shared secret (`WHATSAPP_N8N_GATEWAY_TOKEN`, 32+ random characters, environment-only, never logged, never shown, not echoed in errors, not sent to redirects, only sent over https). n8n enforces it with **Header Auth** on the new gateway trigger, so only Growwex can reach the workflow through that path.
4. Because the original Meta signature is also forwarded, n8n can verify Meta's signature itself later if you ever want defence in depth.
Caveats: the old `whatsapp-webhook` trigger stays unauthenticated so Meta can be pointed back at it (rollback). Until you remove it after the rollback window, forged events can still reach it exactly as today: **no regression, but also no improvement for that path.** A request with only the gateway token and no valid Meta signature is rejected by Growwex's ingress (the token authenticates Growwex *to* n8n; it is not an ingress credential).

## 5. The hard-coded verify token: safe migration plan (value deliberately not reproduced)
The verify token only lets a caller pass Meta's GET handshake on the n8n URL (it cannot read data or send messages). It nonetheless sits in plain text in the workflow and in every export, **including the file you shared with me**, so treat it as exposed and rotate it.
1. Growwex generates a **new** verify token (Engage > WhatsApp Cloud API > Generate). That is what Meta will hold after cutover; the old one is not reused.
2. Before changing anything, copy the **current** token from n8n's `Classify Request` into your password manager as the **rollback token** (Meta needs it if you roll back).
3. Cut over (section 7). From then on Meta verifies against Growwex only.
4. After a stable period (suggest 14 days), edit `Classify Request` and replace the literal with a **new random value**; update the rollback record. (The patched copies already contain the placeholder `REPLACE_WITH_A_NEW_VERIFY_TOKEN`, which fails verification until you set a real one.)
5. Never paste unredacted exports into chats or tickets; use `docs/n8n/whatsapp_delivery_status.redacted.json` as the shareable form. Rotate again if the export circulated widely.

## 6. Exact configuration
**Growwex server environment** (Render > Environment; never commit):
| Variable | Value |
|---|---|
| `ENGAGE_ENCRYPTION_KEY` | key from `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `PUBLIC_BASE_URL` | `https://<your Growwex host>` |
| `WHATSAPP_N8N_FORWARD_URL` | the **Production URL shown on the n8n node "Growwex Gateway Webhook (POST)"** (open the node in n8n, tab *Production URL*, copy). It has the form `https://<your-n8n-host>/webhook/whatsapp-gateway`. **Do not guess the host; copy it.** |
| `WHATSAPP_N8N_GATEWAY_TOKEN` | `python -c "import secrets; print(secrets.token_urlsafe(32))"`; the same value goes into n8n |
| optional | `WHATSAPP_RAW_EVENT_RETENTION_DAYS` (7), `WHATSAPP_EVENT_LEDGER_DAYS` (30). Leave `WHATSAPP_FORWARDING` **unset** (off only if n8n must never receive events). |
In Growwex: save WABA ID, Phone Number ID, Meta App ID, **App Secret**, access token and the **new** verify token; run Test connection. The page must show "Ready for cutover" and forwarding **Active**.
**n8n (apply to a STAGING copy first):**
1. Import `n8n_patch/WhatsApp_Delivery_Status.GATEWAY.STAGING.json` (creates a **new inactive** workflow; paths end in `-staging`).
2. Credentials > New > **Header Auth**: name `Growwex Gateway Token`; header **name `X-Growwex-Gateway-Token`**, value = the token. Open the new trigger and select this credential.
3. In `Classify Request` set `EXPECTED_VERIFY_TOKEN` to a real value. Activate the staging workflow and copy its Production URL for the staging run.
4. For production, make the **same two edits** to the live workflow by hand in the editor (smallest blast radius, keeps the workflow id and history): (a) add a Webhook node, POST, path `whatsapp-gateway`, Authentication = Header Auth with the credential above, connect it to `Classify Request`; (b) connect `Respond OK (200)` to **both** `Extract Statuses` and `Process Incoming Message` and delete `Has statuses[]?`. Use the production-candidate JSON as the reference. (Alternatively deactivate the live workflow and activate the candidate; their `whatsapp-webhook` paths collide, so never have both active.)
**Scheduler (reliable retries):** Render > New > **Cron Job**, same repo and build, same environment variables, command `python manage.py deliver_whatsapp_forwards`, schedule `* * * * *`. (Or a Background Worker running `python manage.py deliver_whatsapp_forwards --loop --interval 30`.) The settings page shows when the dispatcher last ran and warns if events are waiting and nothing has run for 10 minutes.

## 7. Staged migration and rollback
**Stage 0** deploy this release, run `migrate`, set the environment, save credentials in Growwex, schedule the dispatcher.
**Stage 1 staging fan-out (required, not yet done).** Point a staging Growwex's `WHATSAPP_N8N_FORWARD_URL` at the **staging** n8n workflow. Run `python scripts/send_signed_test_event.py <staging-growwex-webhook-url> <phone-number-id>`. Expect: Growwex shows the synthetic message; the staging workflow shows an execution whose `Process Incoming Message` output has the synthetic text; the settings card shows 1 delivered. Break the token in n8n and confirm the delivery waits and retries (403), then fix it and confirm delivery. Send a mixed payload and confirm both extractors produce output.
**Stage 2** apply the two edits to the live n8n workflow (section 6.4) and confirm the **Production URL** of the new trigger equals `WHATSAPP_N8N_FORWARD_URL`. Meta still points at n8n.
**Stage 3 cutover** (quiet period; someone watching n8n executions): in Meta, Callback URL = Growwex's URL, Verify token = Growwex's new token, Verify and save (refused by Growwex until the readiness gate is green).
**Stage 4 verify** with a real lead flow or your own phone: replies and sent/delivered/read/failed show in n8n executions as before and in Growwex; the card shows deliveries succeeding.
**Rollback (immediate):** in Meta set the Callback URL back to `https://<your-n8n-host>/webhook/whatsapp-webhook` and the Verify token to the **rollback token**. n8n's original trigger answers the handshake and receives events again. Let Growwex's outbox drain (Waiting = 0), then unset `WHATSAPP_N8N_FORWARD_URL`. If you already deleted the original trigger, restore it from n8n's workflow history or your export.
After a stable period: delete the old unauthenticated `whatsapp-webhook` trigger (this ends the rollback option) and rotate the rollback token.

## 8. Still unverified (you or a staging run must confirm)
n8n import of the patched file and Header Auth behaviour; n8n production URL and host; Meta accepting the Growwex callback and sending events; that your Meta app is the one used by n8n's `whatsAppApi` credential; Render cron; the Django test suites and migrations; real end-to-end delivery. **Nothing here claims a production cutover or a real n8n delivery has happened.**
