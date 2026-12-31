# Stage 11 — Security audit

## Repository
| Check | Result |
|---|---|
| `origin` of the uploaded project | `github.com/graduall113/kota-money-crm` (that this is what Render deploys is **not verified**) |
| Earlier in Stage 10 / start of Stage 11 | Public; `db.sqlite3` on `main` |
| Re-checked 31 Dec 2026 | No anonymous access (git 401, raw file 404). Appears private or removed — please confirm in GitHub |
| History | Cannot be re-checked without access. When last read it contained `db.sqlite3` in one commit; no literal secrets found by pattern scan. Assume it is still there |
Making it private does not undo copies already taken. Nothing was pushed or rewritten.
The cleanup procedure (rehearsed on a copy) is in `STAGE10_GITHUB_REMEDIATION_GUIDE.md`.

## Changes in this stage
- Production n8n URLs removed from the code, README and test data. **They remain in Git history: treat as exposed.**
  I cannot rotate them: create new webhook paths in n8n yourself.
- Lead webhooks can carry `X-Growwex-Key` (`N8N_LEAD_WEBHOOK_KEY`), sent only to the platform's own environment URLs,
  never to an organisation's custom URL. n8n must be configured to require it (Webhook node → Header Auth).
- `preflight` reports configuration gaps by variable name only.

## Authentication of integrations
| Direction | Mechanism |
|---|---|
| CRM → n8n lead | header key (new, optional until set) |
| CRM → n8n auth e-mail | HMAC signature (existing) |
| Machine → CRM lead API | API key (existing) |
| Calling phone → CRM | bearer token, expiry, revoke (Stage 10) |
| Razorpay → CRM | HMAC signature |
| Meta → CRM (WhatsApp) | verify token and signature (existing tests) |

## Still open
CSP is report-only until you set `CSP_MODE=enforce`; inline styles are allowed. One Pillow advisory
(CVE-2026-137940) has no fix; the app does not use the affected function. No external penetration test.
