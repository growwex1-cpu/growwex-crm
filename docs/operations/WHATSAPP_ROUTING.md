# WhatsApp webhook routing and `ENGAGE_LEGACY_SINGLE_ORG_ROUTING`

Retained, unchanged: **signature verification** with the owning organisation's own app secret, and **strict routing by the event's own identifiers** (`entry[].changes[].value.metadata.phone_number_id`; for template-status events the WhatsApp Business Account id). Unknown, ambiguous or multi-organisation payloads resolve to no organisation and are not processed.

## The legacy fallback
Only when **all** are true: `ENGAGE_LEGACY_SINGLE_ORG_ROUTING` is on (default), exactly **one** WhatsApp configuration exists on the whole platform, the event names no phone number different from the configured one, and the signature verifies. It exists so a Growwex configuration saved before phone-number routing keeps receiving events. It ends by itself when a second organisation configures WhatsApp.

## When is it safe to set `ENGAGE_LEGACY_SINGLE_ORG_ROUTING=0`?
All of these:
1. Growwex's WhatsApp configuration has its **Phone number id** (and ideally WABA id) saved (Engage, WhatsApp Cloud API page).
2. A real inbound message and a delivery-status event have arrived **after** step 1 and were processed under Growwex. **Open item:** the code does not yet record when the legacy fallback (rather than phone-number routing) handled an event, so this cannot be proven from logs today. Until that marker is added (listed in PHASE2_KNOWN_ISSUES.md), confirm by saving the Phone number id, sending a real test message, then switching the flag off on **staging** and sending another.
3. Template-status events (WABA only) also arrive: save the WABA id so they route by `waba_id`.
4. No other organisation depends on the fallback (there can only be one config for it to apply).
Then set `0` and restart; send a test message to confirm. To roll back set `1`. Turning it off with the phone number id **not** saved would make Growwex events return "unknown phone number" and be dropped, so do step 1 first.

Not exercised: live Meta traffic (only signed synthetic events were tested).
