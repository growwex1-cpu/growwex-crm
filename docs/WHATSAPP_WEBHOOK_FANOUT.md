# WhatsApp webhook fan-out: keeping n8n AND adding Growwex  (rev 3: outbox safety fix)

![architecture](webhook_fanout_architecture.svg)

## 0. Rev 3 safety fix (read first)
**The risk that was found:** the outbox row for n8n was created only if the forward URL was valid when the event arrived. An event
that arrived while the URL was missing or invalid was stored with no outbox row; when Meta later retried the identical event it was
recognised as a duplicate, so the row was never created and n8n never got it. That could silently lose an n8n event.
**The fix (now the rule):**
1. For every authentic, non-looped Meta request, the raw event and its n8n outbox row are created **in one database transaction**
   (`WhatsAppForwardDelivery`, unique per `(event, target)`). If either write fails the whole request fails with 500 and Meta retries.
2. Creating the row **never depends on the forward URL**. A missing or invalid URL just leaves the row `pending` (no attempt
   consumed, never marked delivered) until the URL is valid and the dispatcher runs; it then delivers the old events, original bytes
   and original signature. The decision is a pure function (`forwarder.should_queue(mode, looped)`) that has no URL parameter.
3. A duplicate delivery from Meta re-checks that the row exists (idempotent) and never creates a second one. A dispatcher repair
   pass also gives a row to any stored authentic event that lacks one (events stored by an earlier build).
4. Looped requests (`X-Growwex-Forwarded: 1`) get no row. If the authentic copy from Meta arrives later, it is forwarded once.
5. **Explicit opt-out only:** `WHATSAPP_FORWARDING=off` means Growwex is the only receiver. New events then get a `skipped` row (so
   switching forwarding on later does not re-send old events). A missing URL is **not** "off".
6. **Meta verification is gated.** The first "Verify and save" (the cutover click) is refused with HTTP 403 and a plain explanation if the
   App Secret is not saved, or if forwarding is neither valid nor explicitly off. The settings page shows the same blockers and what to
   do. Nothing in Meta changes when it is refused. If a webhook was already verified, a re-verification is allowed even when forwarding
   config is temporarily missing, because events are still accepted and queued durably.
7. Diagnostics: state shown as **Waiting for n8n forwarding configuration**, **Forward URL rejected**, **Active** or **Off (explicit)**;
   queued count and oldest age; a table of failed/unconfirmed deliveries (never pruned until resolved); buttons to deliver waiting
   events now, retry failed/unconfirmed, and (type DISCARD) stop waiting.
Pending, failed and unconfirmed deliveries and their raw bytes are **never pruned**; they are kept until delivered or discarded.

> **Update (rev 4):** your real workflow exports are now audited. The n8n trigger is a generic Webhook node (no re-registration risk). See `docs/N8N_WHATSAPP_INTEGRATION.md` for the audit, the gateway authentication token, exact configuration and the staged cutover; where this older guide differs, that document wins.

## 1. What I found (and what I could not find)
- The project documents only the **CRM to n8n** lead webhook (Django calls n8n, `N8N_LEAD_WEBHOOK_URL`, n8n Cloud). That is a
  different flow and is not touched.
- **Nothing in the project documents how Meta reaches n8n**: not the n8n trigger type, the webhook URL, the verify token, or
  whether n8n checks Meta's signature. Everything about n8n's side below comes from your message and is **unverified**.
- Phase 03 (first version) gave Growwex a single-consumer endpoint. Its warning that switching the callback would stop n8n was
  correct. This document replaces that limitation with a fan-out.

## 2. Existing flow vs new flow
**Today (as you describe it):**
`Meta  --signed POST-->  n8n webhook`   and   `n8n  --send API-->  Meta`

**After cutover (Option B):**
```
Meta --signed POST--> Growwex /engage/webhook/whatsapp/
        1 verify X-Hub-Signature-256 on the raw body      (invalid = 403, nothing stored)
        2 commit raw event + forwarding-outbox row        (own transaction, sha256-unique)
        3a Growwex processes its copy                     (idempotent; re-runnable from stored bytes)
        3b outbox -> n8n: original bytes + original X-Hub-Signature-256 (+ X-Hub-Signature, Content-Type, User-Agent)
        4 reply 200 to Meta
n8n --send API--> Meta                                    (unchanged; never goes through Growwex)
```
n8n receives the same bytes Meta sent, with Meta's original signature, so anything n8n does today (including its own
signature check, if any) keeps working. The body is forwarded as raw bytes, never parsed and re-serialised.

## 3. Options evaluated
| | A. n8n stays the receiver and forwards to Growwex | B. Gateway verifies and forwards to both (chosen, built into Growwex) | B'. Separate gateway service |
|---|---|---|---|
| Edits the live n8n workflow | **Yes** (an HTTP node must be added). You ruled this out. | No | No |
| Raw-body fidelity | Hard: n8n must expose the raw bytes and header; easy to forward re-serialised JSON, which breaks the signature | Yes, by construction | Yes |
| If n8n is down | Growwex gets nothing | Growwex unaffected; n8n delivery retried for about 4 days | Both retried |
| If Growwex is down | Unaffected | **n8n's inbound events are delayed** (Meta retries; see 8) | Unaffected |
| New infrastructure | none | none (reuses Django + DB) | a new always-on service and account |
Chosen: **B**, because it is the only option that needs no change to n8n and could be built and tested from this repository.
Its real cost is coupling: **Growwex's uptime becomes a dependency of n8n's inbound WhatsApp events.** On a sleeping free
instance that is a risk. Recommendation: run Growwex always-on (or move the ingress to a tiny independent gateway, B', later;
the outbox design here ports directly).

## 4. Delivery and retry strategy
- Durable first: the raw event and its outbox row are committed together before any processing; only a failed commit returns 500 (Meta retries). Queueing does not depend on the forward URL (see section 0).
- Outcomes: **2xx = delivered**. Cannot connect or any non-2xx answer (including 404 from an inactive n8n workflow, 429, 5xx) =
  **retry** with back-off 30s, 2m, 10m, 30m, 1h, 3h, 6h, 12h, 24h, 24h, 24h (12 attempts, about 4 days), then **failed** (visible, one-click retry for admins).
- **Request sent but no answer in 15s = unconfirmed**: n8n may have processed it, so it is **not** resent automatically (that would risk a duplicate); admins can resend.
- Redirects are not followed. Each attempt is claimed with an atomic update and a 2-minute lease, so two workers never send the same row at once.
- Draining: a background thread after each event, plus `python manage.py deliver_whatsapp_forwards [--loop]` for a scheduler (Render cron every minute). Without a scheduler or traffic, retries wait for the next event, so **schedule it**.
- Growwex-side failures are retried from the stored bytes (5 attempts). Stored raw events are pruned after 7 days (`WHATSAPP_RAW_EVENT_RETENTION_DAYS`) once processed and nothing is pending.

## 5. Duplicates and loops
- Growwex: identical request bodies are stored once (sha256 unique); different requests carrying the same message or status are stopped by the event ledger.
- n8n: receives each stored event once under normal conditions with a stable `X-Growwex-Event-Id`. Duplicates are possible only if n8n answered an error after partly processing, or an admin resends an unconfirmed event. If your workflow does not de-duplicate by message id, treat that as a known risk.
- Loops: forwarded requests carry `X-Growwex-Forwarded: 1`; a request that arrives with it is processed but never forwarded; a forward URL that points at Growwex's own webhook is refused (shown as "Forward URL rejected").

## 6. Required changes
**Django (done in this release):** models `WhatsAppRawEvent`, `WhatsAppForwardDelivery` (migration `engage/0002`), `engage/whatsapp/forwarder.py`, `gateway.py`, the webhook view, a "Forwarding to n8n" card, retry endpoint, command `deliver_whatsapp_forwards`.
**Server environment:** `WHATSAPP_FORWARDING` (leave unset, or `off` only if n8n should never receive events), `WHATSAPP_N8N_FORWARD_URL` (n8n's *production* webhook URL; kept secret, never displayed), `PUBLIC_BASE_URL`, `ENGAGE_ENCRYPTION_KEY`, and the **App Secret saved in Growwex** (without it every event is rejected, so this must be done before cutover).
**n8n: no workflow changes.** **Meta: one manual change at cutover** (callback URL and verify token). I will not and cannot do that for you.

## 7. What I still need from you (not discoverable from the code)
1. **Which n8n trigger receives Meta's events: the "WhatsApp Trigger" node or a generic "Webhook" node?** This is critical. The WhatsApp Trigger node may re-register Meta's callback itself whenever the workflow is activated or n8n restarts; if so it could silently point Meta back at n8n and bypass Growwex. Verify after cutover and again after any n8n restart or workflow re-activation.
2. n8n's **production** webhook URL (not the test URL) for `WHATSAPP_N8N_FORWARD_URL`, and the **verify token n8n/Meta currently use** (you need it for rollback).
3. Whether n8n checks `X-Hub-Signature-256` (and with which app secret), and its "Respond" mode (immediately, or when the last node finishes: slow workflows produce "unconfirmed").
4. Whether the workflow de-duplicates on the message id.
5. Which webhook fields the app is subscribed to today (the gateway forwards everything it receives, so n8n keeps what it had).
6. Confirmation that Growwex and n8n use the **same Meta app** (a callback belongs to one app).

## 8. Safe migration plan
**Stage 0: prepare (no Meta change).** Back up the database. Deploy this release, run `migrate`. Set `ENGAGE_ENCRYPTION_KEY`, `PUBLIC_BASE_URL`. In Growwex save the WABA ID, Phone Number ID, **App Secret**, token and a verify token; run Test connection. Schedule `deliver_whatsapp_forwards`.
**Stage 1: dry run on staging.** Use a staging Growwex (or production with forwarding pointed at a throwaway receiver, never the real n8n URL). Send `scripts/send_signed_test_event.py` and confirm: Growwex shows the event under Recent messages, the receiver got identical bytes with the same signature, "Forwarding to n8n" shows 1 delivered. Stop the receiver, send another, confirm it waits and retries; restart it and confirm delivery. Optionally rehearse the cutover click on a Meta **test** WABA first.
**Stage 2: set production forwarding.** Set `WHATSAPP_N8N_FORWARD_URL` to the production n8n URL. Meta still points at n8n; nothing changes yet. On the settings page confirm "Ready for cutover" and state **Active**; Meta's verification is refused until this is true.
**Stage 3: cutover (low-traffic time, someone watching n8n executions).** In Meta > WhatsApp > Configuration > Webhook > Edit: Callback URL = Growwex's URL, Verify token = Growwex's token, Verify and save. Meta's save is immediate, so this click is the cutover.
**Stage 4: verify.** Send a real test through n8n's normal flow to your own phone and reply. Confirm in n8n: the reply and the sent/delivered/read statuses arrive as before. Confirm in Growwex: the reply is under Recent messages and Forwarding shows them delivered. (Statuses for messages that n8n sent are recorded as unmatched in Growwex: it never invents message rows.) Re-check item 7.1.
**Rollback (any time, takes effect immediately).** In Meta set the Callback URL and Verify token back to n8n's. n8n was never changed, so it receives events again at once. Then let the outbox drain (Waiting = 0 in Growwex) and unset `WHATSAPP_N8N_FORWARD_URL`. Events that arrived during the Growwex window were stored and keep being delivered to n8n until the outbox is empty, so none are lost. Keep the rollback values written down **before** Stage 3.

## 9. Security and privacy
Signature is verified by Growwex before anything is stored; n8n still receives the original signature to verify itself. The forward URL is env-only and never shown. **Growwex now also stores inbound customer messages (the body of text replies) and the raw event bytes for up to 7 days**; make sure that is acceptable under your privacy policy and tell customers where relevant. Delivery rows hold no message content.

## 10. What has and has not been proven
Executed here: 18 Django-free tests of the forwarder and of the Rev 3 queue/readiness decisions (the 13 original tests run against a **real local HTTP server** standing in for n8n byte-identical body, original signature still verifies at the receiver, same events and timestamps on both sides, retry/unconfirmed/redirect/unreachable outcomes, loop-URL refusal, schedule; the 5 new ones prove queueing ignores the URL, off is explicit-only, and the verification gate), plus the earlier 43 unit tests.
**Not executed:** the Django gateway and its 46 fan-out tests (about 21 added in Rev 3) (no Django here), anything against real Meta or the real n8n. **Fan-out is therefore not proven in your environment.** **Not production-ready.** Do not switch the callback until the Django tests, migration check and a staging fan-out (Stage 1) pass in your environment.
