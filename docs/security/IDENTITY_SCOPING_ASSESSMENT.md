# Assessment: organisation-scoped usernames and e-mail addresses (item 6A)

**Decision: NOT changed in this pass.** Making identities organisation-scoped is an authentication redesign, not a safe shortcut.

## Today
`auth.User.username` is globally unique (Django default). Sign-in accepts "e-mail / username" (`EmailAuthenticationForm`); password reset finds users by e-mail (`crm/auth_tokens.py`, `Q(email__iexact=...)`, refuses ambiguity); the create-staff form rejects an e-mail or username already used anywhere (`crm/forms.py`, to prevent one account shadowing another at sign-in).

## What breaks if identities become per-organisation
1. **Login ambiguity.** The same `alice@x.com` in two organisations means the login form can no longer identify the account from the name alone. It needs an organisation selector, an organisation slug in the URL (`/o/<slug>/login/`) or an e-mail-first discovery step. Every existing bookmark, the n8n e-mail links and the Android app would need to carry the organisation.
2. **Password reset.** Today one e-mail maps to one user. With duplicates, a reset must be scoped to an organisation, and the reset e-mail itself becomes a way to confirm which organisations an address belongs to (enumeration).
3. **Platform Owner and Django admin.** Both authenticate by username; the owner account must remain globally unique and outside any organisation.
4. **Database.** `auth_user.username` is a Django core table with a global unique index. Per-organisation usernames need either a custom user model (invasive migration of every foreign key to `auth_user`) or a separate `login_name` field on the membership plus a custom backend, and a data migration for every existing row. Neither is reversible without care.
5. **Throttling and audit** key on the submitted identifier; they would need the organisation added.

## Current exposure (accepted, documented)
An Organisation Admin creating staff can learn that an e-mail/username is already used elsewhere on the platform (validation message). Impact: low (existence of an address, no data).

## Safe interim measures already in place
Generic sign-in/lock messages, throttling, and ambiguity-refusing password reset.

## Recommendation
Keep global uniqueness for v1. If tenants need the same e-mail in several organisations, do it as its own project: organisation-scoped login URLs + `Membership`-level login names + custom backend + staged data migration + rehearsal. Needs owner approval; not started.
