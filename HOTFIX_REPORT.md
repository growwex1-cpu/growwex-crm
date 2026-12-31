# Hotfix report: staff e-mail verification, n8n auth e-mail delivery, exclusive Super Admin

Branch `hotfix/auth-email-and-super-admin` (from the merged Phase 1 code; no tenancy changes, nothing pushed or deployed).

## A. Staff e-mail verification and auth e-mail delivery

### Root causes (from the code, plus the contract run described below)
1. **"E-mail not verified" after a successful save was a display bug, not a persistence bug.** `_save_identity` persists `email_verified`
   correctly (the form field, POST name `mark_verified`, the save and the existing test all agree). But `templates/base.html` wraps every page in
   `{% with profile=request.user.staff_profile %}`, which replaced the credentials view's own `profile` variable with the **signed-in admin's** profile.
   The chip and the role text therefore showed the admin's state. Only this page passed a variable named `profile`.
2. **Verification and reset used different webhook settings.** Reset uses the *Password Reset Email* card, verification the *Staff Welcome Email* card.
   One configured card (or only `N8N_AUTH_EMAIL_WEBHOOK_URL` via the other path) left the other failing with "not configured" before any request was made.
   They are the same n8n workflow, so the Staff Welcome card now falls back to the Password Reset card's URL (then the environment variable).
3. **Why nothing appeared in n8n Executions, and why the reason was invisible.**
   * A self-service reset for an address not marked verified (`PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL`) is ignored on purpose (no account enumeration) and
     left no trace anywhere; combined with cause 1 the admin believed the address was unverified.
   * n8n's Header-Auth webhook rejects a missing/wrong `X-Growwex-Key` with HTTP 403 **and records no execution**. Django sends that header only when
     `N8N_WEBHOOK_KEY` is set, so an unset value looks exactly like "nothing arrives".
   * The answer n8n's own workflow gives ("bad signature", "link not allowed", ...) was discarded, the stored `last_error` was never shown, nothing was logged.
4. **Signing is compatible** (`scripts/test_auth_email_contract.py` runs the workflow's real validation JavaScript against the CRM's real signing code:
   9/9 cases, including the exact error for a wrong secret, a missing secret, a stale timestamp, a foreign link and the unconfigured template).

I cannot see your live environment, so I cannot say which of the values below is wrong there. `diagnose_auth_email` tells you without printing a secret.

### The three variables (do not mix them up)
| Variable | Purpose | Must equal |
|---|---|---|
| `N8N_WEBHOOK_KEY` | sent as header `X-Growwex-Key` | the value of the n8n **Header Auth** credential on the Webhook node |
| `N8N_WEBHOOK_SECRET` | HMAC secret; never sent, only the signature | `SIGNING_SECRET` in the workflow's "Validate & Build E-mail" node |
| `N8N_AUTH_EMAIL_WEBHOOK_URL` (or the Integrations cards) | the production webhook URL | n8n's PRODUCTION URL of the ACTIVE workflow |
Also: `PUBLIC_BASE_URL` must equal `ALLOWED_LINK_PREFIX` in the same workflow node.

### Changes
* `templates/staff/staff_credentials.html`, `crm/views_credentials.py`: context variable renamed `target_profile` (no longer shadowed); the success message says
  when the e-mail was marked verified; the last delivery reason and an "E-mail delivery is not fully set up" panel (variable NAMES only) are shown.
* `crm/webhooks.py` (+ `views_integrations.py` label): Staff Welcome falls back to the Password Reset card URL.
* `crm/auth_tokens.py`: n8n's `error` string is captured (reduced to safe characters, no `:`/`/`), mapped to an actionable sentence (no secret in it);
  one safe log line per attempt (event, workflow, source, host, status, reason; **no e-mail, token, URL path, key or secret**); one-time warnings when
  `N8N_WEBHOOK_KEY` / `N8N_WEBHOOK_SECRET` are empty; `eligibility()` logs *why* a self-service reset was ignored (`reason=not_verified`, ...); admin messages show the reason.
* `crm/management/commands/diagnose_auth_email.py` (read-only; `--probe` sends n8n's harmless test event, never an e-mail).
* Unchanged on purpose: password-reset security, rate limits, token expiry, single use, duplicate protection, and **no address is ever verified because a reset was requested**.

## B. Exclusive Super Admin
Exactly one Super Admin: the existing owner (whoever already holds the Django superuser flag; nothing is hard-coded, no user is changed).
| Layer | Enforcement |
|---|---|
| Dropdowns | `assignable_roles` / `can_assign_role` never offer or allow the Super Admin role, for anyone (the owner's own role is shown fixed, not editable) |
| Forms | `StaffCreateForm`/`StaffEditForm.clean_role` reject it; the owner's role field is disabled |
| Views | a POST that names `super_admin` for an account that does not already hold it: **403 + audit entry** (`staff_add`, `staff_edit`) |
| Service | `rbac.apply_role` raises `SuperAdminProtected` for any grant or removal; look-alike custom roles ("Super Admin", "SUPERADMIN") are refused |
| Model | `pre_save` on User: no new `is_superuser`, no `is_staff` for non-Super-Admins, owner cannot lose either flag; `pre_delete`: a Super Admin cannot be deleted; `pre_save` on StaffProfile and `m2m_changed` on groups: the role/group alone cannot grant power. Covers the Django admin, forms, scripts and future code |
| Server shell | appointment is possible only when **no** Super Admin is active (fresh install / lock-out) via `createsuperuser`, `create_initial_superuser` or `promote_super_admin`; `create_initial_superuser` with a different `DJANGO_SUPERUSER_USERNAME` now creates nothing |
| Visibility | `manage.py show_super_admins` (read-only). If an older install has several superusers they are listed, never downgraded |
Switch: `EXCLUSIVE_SUPER_ADMIN` (default `1`). Legacy tests run with it off; `crm/tests_exclusive_super_admin.py` turns it on.
**Residual paths (need database/code access, not the application):** `QuerySet.update(is_superuser=True)`, raw SQL and a direct database edit bypass signals.

## Tests
* Executed: `compileall`; `static_django_check` 0 errors; `static_checks` PASS; `static_consistency` OK; `check_names`; **auth e-mail contract 9/9**;
  n8n workflow harness 58/58; frontend logic 22/22; standalone Python 63/63.
* Written, NOT executed (Django cannot be installed in this environment): `crm/tests_auth_email_regression.py` (34 methods: checkbox persistence, chip shows the
  staff member's state, reset dispatch, never auto-verify, header key + HMAC, fallback, failure reasons, no secret in page/log/output, diagnosis command) and
  `crm/tests_exclusive_super_admin.py` (28 methods: absent from dropdowns, normal staff still created, forged POSTs, self-promotion, unauthorized admins,
  owner keeps access and cannot be demoted, only the owner is Super Admin, bootstrap/recovery, commands, groups/profile guards, existing multi-superuser installs).
  One existing assertion changed intentionally (`HTTP 401` now followed by what to check). Run: `python manage.py test --settings=kota_money.settings_test`.
* No migration was added or changed in this hotfix.

## After deploying
1. `python manage.py show_super_admins` (expect exactly one). 2. `python manage.py diagnose_auth_email --probe`.
3. Staff -> Credentials: tick "mark as verified", Save: the chip must now say "E-mail verified". 4. Send a verification and a reset e-mail; any failure now shows its reason.
