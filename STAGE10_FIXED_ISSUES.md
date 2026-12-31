# Stage 10 — Fixed / Added
| Item | Before | After |
|---|---|---|
| Invoice Generator | missing | complete module |
| Self-registration toggle | did nothing | removed; invitations added |
| Calling tokens | never expired, no permanent revoke, unlimited pairing guesses | expiry, rotation, revoke, rate limit |
| CSP | none | nonce-based, configurable; inline event handlers moved to files |
| Hosts / CSRF origins | hardcoded | environment variables (same defaults) |
| HSTS | only the duration | subdomain and preload switches |
| Organisation API key issue/revoke | no step-up | step-up for accounts with a second factor |

Database: two **additive** migrations (`tenancy/0013`, `crm/0036`): new tables and nullable/blank columns only.
