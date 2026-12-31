# Stage 11 — Production readiness report
# NOT READY
See `STAGE11_FINAL_BLOCKERS.md` for the eight actions.

## Results
| Check | Status |
|---|---|
| Django tests, SQLite / PostgreSQL 16 | PASS 2274 / 2274 each |
| Django check, migration check | PASS |
| Templates, URLs, JavaScript, tenancy guard, standalone, n8n and Sheets JS tests | PASS |
| Browser, CSP enforced: 42 pages, passkey (virtual), invoice, invitation, Quick Add | PASS |
| Business journey, 16 steps | PASS (mock n8n and SMTP) |
| Upgrade from old `main`, fresh install, restore | PASS (synthetic data) |
| Load 10–100 users | Measured; capacity on Render NOT TESTED |
| Dependency audit | 1 advisory without fix |
| Real integrations, real devices, production | BLOCKED / NOT TESTED |

## Defects found and fixed in this stage
1. **New organisations had no requirement list, so their staff could not create a single lead.** Now seeded;
   `seed_org_catalog` repairs existing ones.
2. Production e-mail backend was hardcoded to print to the console: no e-mail could ever be sent.
3. Fresh install: the first Super Admin belonged to no organisation.
4. Lead webhooks had no authentication; production webhook URLs were written in the code.
5. Invoice and receipt e-mails and Razorpay payment links did not exist; added.

**Behaviour change:** without the n8n variables (or Settings → Integrations) leads are no longer sent anywhere.
