# Retiring the shared legacy `N8N_API_KEY` safely

**This pass revokes nothing and changes no production value.** `N8N_API_KEY` still maps to Growwex exactly as before; Growwex automation, `KM-<pk>` lead ids, Lead Sync and existing n8n workflows are untouched.

## What exists now
- Per-organisation keys (`OrganizationApiKey`, SHA-256 hash only, prefix `gwx_`) are issued from the organisation dashboard or the command below. A key resolves to **one** organisation; no header/body/URL can pick another (tested: `tenancy/tests_api_keys.py`).
- The legacy shared key is accepted for the Growwex organisation only. Each use is recorded (timestamp only, at most every 5 minutes, never the key) under Platform setting `legacy_n8n_key_last_used`, with a log warning.
- Kill-switch `N8N_LEGACY_KEY_ENABLED` (default `1` = accepted). Nothing in the code ever sets it to `0`.
- Found and fixed while testing isolation: n8n acknowledgement keys (`AutomationLog.key`) were one global namespace, so one organisation's ack could suppress another's reminder/sync alert. Keys are now namespaced `o<orgid>:` for every organisation **except Growwex**, which keeps its plain existing keys (so no reminder is repeated at deployment).

## Migration plan (Growwex)
1. **Status:** `python manage.py n8n_key_migration status`
2. **Issue** a Growwex key (shown once; revokes nothing): `python manage.py n8n_key_migration issue --org growwex --purpose leads`
3. Put the key in a secret store. Verify without printing it: set an env var `NEWKEY`, then `python manage.py n8n_key_migration check --key-env NEWKEY` must print `Key resolves to: growwex`.
4. **Staging first:** change ONE n8n workflow's credential (header `X-N8N-API-KEY`) to the new key and run it; confirm leads still arrive as `KM-<pk>` and follow-up pulls/acks work. Repeat per workflow (lead create, follow-up reminders, sync health, calling report).
5. Watch `n8n_key_migration status`: when "Legacy key last used" stops advancing for a full week of all schedules, every caller has moved.
6. **Owner decision (not automatic):** set `N8N_LEGACY_KEY_ENABLED=0` on Render. If any caller breaks, set it back to `1` (instant restore, key still exists).
7. After a quiet period and owner approval, remove `N8N_API_KEY` from the environment. Until then do not revoke it.

## Per-organisation onboarding (other organisations)
Use the organisation dashboard (Organisation Admin) or the platform console; rotation = issue new, update n8n, revoke old (`api_key_revoke`). Keys are listed by prefix only.

## Rollback
At any point: `N8N_LEGACY_KEY_ENABLED=1` restores the legacy path; organisation keys can be revoked individually.
