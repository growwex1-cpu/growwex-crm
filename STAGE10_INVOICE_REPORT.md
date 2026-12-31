# Stage 10 — Invoice Report
Platform Management → **Invoices** (`/platform/invoices/`), Super Admin only.

| Feature | Status |
|---|---|
| PDF follows your template (A4, navy/gold, Inter, ₹) | Done |
| Create, edit, delete; unique numbers `GWX-YYYY-NNN`, never reused | Done |
| Customers with ID `GWX-C0001`, customer-wise history | Done |
| Items with plan, duration, quantity, price, discount; totals computed on the server; amount in words (lakh/crore) | Done |
| Paid / Unpaid / Partially paid / Overdue / Cancelled; search and filter; 10 per page | Done |
| Receipts `RCPT-00001`, reversal (never deleted), over-payment refused | Done (no separate receipt PDF) |
| Download PDF, open to print | Done |
| UPI QR with the balance amount | Appears once a UPI ID is configured; scan it once with a real app |

**Rules:** an invoice with receipts cannot be deleted; reverse the receipts, then it is cancelled and kept.
Customer and business details are copied onto the invoice; re-saving refreshes business/bank details.

**GST:** off by default; the "not registered under GST" line is printed. GSTIN and rate are accepted only when you tick
"GST registered", and only for invoices created afterwards. A registered-GST layout is basic (no CGST/SGST split, HSN/SAC);
ask a tax adviser before using it.

**You must configure** (Invoices → Invoice details): business address, bank name, account holder, account number, IFSC, UPI ID.
They print as blank lines until then; nothing was invented. Phone, e-mail, the "NEW YEAR 2027" badge and the terms text
come from your template and are editable. Company stamp and signature are empty boxes.

Invoices are not posted to the Company Finance ledger automatically (avoids double counting).
