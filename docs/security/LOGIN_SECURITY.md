# Login security guide (rate limiting and brute-force protection)

Code: `tenancy/throttle.py`. Enforced **inside the authentication backend** (`AUTHENTICATION_BACKENDS[0] = tenancy.throttle.ThrottledModelBackend`), so every route that calls `authenticate()` with a request is covered: the CRM login, the Django admin login, and any future form. Non-HTTP callers (management commands, `Client.login()` in tests) are not throttled.

## Controls
| Scope | Counted per | Limit (failures / window) | Lock steps (progressive, last = cap) |
|---|---|---|---|
| `login:acct` | submitted username/e-mail (existing or not) | 8 / 15 min | 1, 2, 5, 15 min |
| `login:pair` | that name from that IP | 5 / 15 min | 1, 5, 15 min |
| `login:ip` | one IP trying many names (credential stuffing) | 40 / 15 min | 1, 5, 15, 30 min |
| `owner:acct` | Platform Owner account | 4 / 15 min | 2, 10, 30, 60 min |
| `owner:ip` | IP failing against owner accounts | 10 / 15 min | 5, 15, 60 min |
| `mfa:user` | owner, MFA/re-auth/enrolment guesses | 5 / 10 min | 1, 5, 15, 30, 60 min |
| `mfa:ip` | IP, MFA guesses | 20 / 10 min | 1, 5, 15, 30 min |

Rules: every lock **expires**; nothing is disabled or permanently blocked. Escalation level decays after 6 quiet hours. While a scope is locked the password is **not even checked**, so a correct password gives no signal and cannot succeed. A failure while already locked does not escalate further. The IP limits are deliberately generous (40) so a whole office behind one NAT address is slowed, not shut out; per-account limits protect individual accounts.

## Messages (no account enumeration)
Wrong password, unknown user and inactive account all show the same text. A lock shows the same "Too many sign-in attempts. Please wait about N minute(s)" for existing and non-existing names (tested).

## Success reset
A successful sign-in clears the account, account+IP and owner-account counters. It does **not** clear the IP counter (one good login must not erase evidence of a stuffing run; it expires by itself).

## Audit (`PlatformAuditLog`)
`auth_lockout` (scope, duration), `credential_stuffing_suspected` (IP scopes), `owner_login_failed` (every failed owner password), `mfa_failed`, `mfa_locked`. No usernames or IPs are stored in the throttle table (keyed HMAC hashes only); audit rows carry the validated client IP.

## Configuration
| Variable | Default | Meaning |
|---|---|---|
| `AUTH_THROTTLE_ENABLED` | `1` | Emergency off-switch only |
| `AUTH_THROTTLE_TRUSTED_PROXIES` | `0` | Number of trusted reverse proxies. **Set to `1` on Render** so the real client IP (right-most `X-Forwarded-For` entry beyond the proxy) is used. With `0` the header is ignored and every user behind Render's proxy would look like one IP |
| `AUTH_THROTTLE_RULES` (settings dict) | built-in table | Override any scope with `Rule(limit, window, steps)` |

> **Deployment note (action needed):** set `AUTH_THROTTLE_TRUSTED_PROXIES=1` on Render. Left at `0`, the per-IP scopes see Render's proxy address for everyone.

## Operations
- Lift a lock early: `python manage.py auth_throttle_clear --username jane --ip 203.0.113.9`
- Purge old counters: `python manage.py auth_throttle_clear --purge-older-than-days 30`
- Attack-in-progress signals: repeated `credential_stuffing_suspected` / `auth_lockout` in Platform Activity.

## Not covered (documented)
Password-reset requests and the Android device pairing endpoint have their own existing protections and were not changed. A distributed attack using thousands of IPs against one account is bounded by `login:acct`/`owner:acct`, at the cost that an attacker can keep a victim account in short, expiring locks (the owner can use the clear command; owner MFA still protects the account).
