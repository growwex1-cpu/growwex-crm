# Stage 11 — Final blockers

## Verdict: NOT READY for production
The code passes its tests and the business journey works in a local rehearsal. Launch is blocked by things that only
the owner can do or that could not be verified.

## Must be done before launch
| # | Blocker | Action | How to confirm |
|---|---|---|---|
| 1 | Unknown what production runs today | In Render, check the deployed repo, branch and commit, and the database type | You can name all three |
| 2 | No production backup | Follow the migration guide, step 1, and restore it once into a spare database | Row counts match |
| 3 | Uploaded files are lost on every deploy with local storage | S3-compatible storage, or a persistent disk with `MEDIA_ROOT` | `preflight` |
| 4 | E-mail not configured | SMTP variables; password reset also needs the n8n auth-e-mail webhook and `PUBLIC_BASE_URL` | Receive a real reset and invitation |
| 5 | Lead sync has no default URL any more | Set the three n8n lead variables (or Settings → Integrations) and require the header in n8n | Create a lead, see it in the Sheet |
| 6 | Data was publicly downloadable | Change the passwords of the accounts in the old `db.sqlite3`; rotate the old webhook paths; clean history | Remediation guide (Stage 10) |
| 7 | No integration has been tested against a real service | One real e-mail, lead sync, WhatsApp webhook, Razorpay **test mode** payment | Each observed by you |
| 8 | Capacity unproven | Run the Locust file against a staging copy on your actual Render plan | p95 you accept |

Before blocker 1-5 are closed: NOT READY. With 1-7 closed: CONDITIONALLY READY (launch with few users and watch).

## Not blockers, but know them
- Paying an invoice does **not** change the organisation's subscription; the Super Admin updates it by hand.
- WhatsApp has connection and incoming webhooks; sending messages from inside the CRM is not built.
- A Razorpay refund is written to the finance ledger only; reverse the invoice receipt by hand.
- The Android calling app is not in this code base and does not rotate its token.
