# Stage 11 — Integration report
Legend: **mock** = exercised against a local stand-in; it does not prove the real service works.

| Integration | Feature | Status |
|---|---|---|
| n8n | lead create/update, header key, record key, queue, retry | PASS (mock). Live: BLOCKED |
| n8n workflows | duplicate prevention, error notifications | PASS (58 existing JS tests). Live: BLOCKED |
| Google Sheets | row colours, multi-tab | PASS (Apps Script tests in `google_sheets_row_colour/`). Live: BLOCKED |
| WhatsApp Cloud API | verification, signature, incoming, forwarding | PASS (existing tests). Live: BLOCKED. Sending from CRM: not built |
| Razorpay | payment link for an invoice (**new**), signed webhook, duplicate and over-payment protection, failed payment logged | PASS (mock). Test mode: BLOCKED (no keys) |
| UPI | QR on invoice | Generated. Scan with a real app: NOT TESTED |
| SMTP | demo, invitation, invoice e-mail and receipt e-mail (**last two new**) | PASS (local SMTP server). Real provider: BLOCKED |
| Password reset e-mail | via n8n auth webhook | PASS (tests/mock). Live: BLOCKED |

Notes
- The `Idempotency-Key` header identifies the **lead record** (for Sheet upsert), not one event. Do not de-duplicate
  events on it in n8n, or updates will be dropped.
- Razorpay: add a webhook to `/api/payments/razorpay/webhook/` with events `payment.captured`, `payment_link.paid`,
  `payment.failed`, `refund.processed`; set `RAZORPAY_GST_PERCENT=0` while not GST registered. Verify in test mode that
  the link's notes arrive; if a payment is not matched, record it by hand.
- Lead retries run when `manage.py process_lead_sync` runs (worker or cron); the first attempt is made at save time only
  where inline sending is configured. Check the queue under Operations after launch.

## Business journey (gunicorn + PostgreSQL, production settings, mock n8n/SMTP): 16 / 16 PASS
demo request → approval → activation mail → admin MFA → staff invite → lead → assignment → follow-up + phone sync →
status → n8n events → reports → invoice PDF + mail → receipt + signed webhook → subscription updated (manually).
