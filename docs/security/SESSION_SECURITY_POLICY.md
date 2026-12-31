# Platform Owner session security policy

Code: `tenancy/security.py`, `tenancy/owner_security.py`. Applies to Platform Owners only; organisation users keep the existing Django session behaviour.

| Control | Default | Range | Where to change |
|---|---|---|---|
| Idle timeout | 30 min | 5-120 | Global settings *or* `PLATFORM_OWNER_IDLE_TIMEOUT_MINUTES` |
| Absolute lifetime | 8 h | 1-24 | Global settings *or* `PLATFORM_OWNER_SESSION_MAX_HOURS` |
| Re-authentication window | 10 min | 1-60 | Global settings *or* `PLATFORM_OWNER_REAUTH_MINUTES` |
| MFA required | on | - | **Environment only**: `PLATFORM_OWNER_MFA_REQUIRED` (cannot be weakened from inside the app) |

Precedence: value saved in Global settings (clamped to the range; junk is ignored) > environment > default. The settings page rejects out-of-range numbers.

## Behaviour
- **Rotation:** Django rotates the session key at password sign-in; it is rotated again after MFA success.
- **Idle / absolute expiry:** checked on every request by `OwnerSecurityMiddleware`. Expiry logs the owner out, writes `owner_session_expired_idle` / `owner_session_expired_absolute`, redirects HTML to the sign-in page and answers JSON/XHR with `401 session_expired`. The idle stamp is written at most every 30 s.
- **Logout:** server-side session deleted; replaying the old cookie gets nothing (tested). `owner_logout` is audited.
- **Step-up (re-authentication):** these actions need password + current authenticator code within the window, otherwise the POST is refused (audited `reauth_required`) and the owner is sent to the confirm page: create/edit/suspend/activate/archive organisation, subscription changes, membership actions, package create/edit, global settings. Reading pages needs no re-authentication.
- **Workspace switching:** requires a signed-in, MFA-verified owner; non-owners get 404; each open/close is audited (`workspace_open`, `workspace_close`) with actor and organisation.
- **Old sessions after MFA reset/disable/re-enrol:** invalid immediately (factor generation changes), plus the reset command deletes the sessions.
- **Suspended organisations:** take effect on existing sessions (tested).

## Recommended production values
Idle 20-30 min, absolute 8 h, re-auth 5-10 min. `SESSION_COOKIE_SECURE`/`HTTPONLY`/`SAMESITE` are already set by the production settings.
