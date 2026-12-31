# Phase 2: independent security re-audit

Status key: **PASS** · **FAIL** · **NOT RUN** · **BLOCKED** · **MANUAL REVIEW**
Method: the previous 92-test result was NOT trusted. The code was re-read, new probes were written (`tenancy/tests_reaudit.py`, `tests_isolation.py` additions, `tests_platform.py` additions), the application was driven in a real browser, and every previous claim was re-executed. All tests below run with two real organisations (A, B), separate users and records, `TENANCY_MODE=enforce`, and WITHOUT the legacy default-Growwex context.

## 1. Findings (all fixed unless stated)
| # | Severity | Finding | How it was found | Fix and proof |
|---|---|---|---|---|
| 1 | **High** | `platform_scope()` (used by every `/platform/` view) silently made an inner `organization_context(org)` unscoped. Creating the first admin of a NEW organisation therefore read `Role.objects.first()` across all organisations and could attach **Growwex's Role** to the new organisation's staff profile | New write-time guard "a row may not point at another organisation's row" raised in the wizard tests | `organization_context` now always overrides an enclosing `platform_scope`; tests `ExplicitContextBeatsPlatformScopeTests` (3) |
| 2 | Medium | Wizard HTML rendered `name` and `email` twice; the empty duplicate won on submit, so creating an organisation from the UI failed | Real browser (invisible to the server-side tests, which post dictionaries) | Fields rendered from explicit step lists; test `WizardHtmlTests` asserts each field appears exactly once |
| 3 | Medium | Support-mode (workspace) banner never rendered (template could not read a session key containing a dot) and CRM pages had no banner at all, so an owner could forget they were inside another organisation | Real browser | Banner on every page while inside a workspace; `SupportModeBannerTests` |
| 4 | Medium | Temporary admin password and new API key were stored in the session store until viewed | Code review | Rendered into the single response only; tests assert they are not in any session row, the audit log or the database (only the key hash is stored) |
| 5 | Medium | `lead_prefix` was editable and cached in-process without expiry. Editing it would have changed every displayed Lead ID (breaking Sheet/n8n matching) and other worker processes would have kept the old value | Code review of the cache | Unique, locked after creation (`tenancy 0004`), 5-minute cache TTL |
| 6 | Medium | WhatsApp legacy fallback routed any unmatched event (including events for a different phone number) to the only configured organisation | Task item 7 audit | Narrowed (section 7), switchable off, tests `LegacyWhatsAppRoutingTests` |
| 7 | Low | Service-layer `assign_*` did not check the target user's organisation (HTTP paths were already safe through `active_staff()`) | FK-injection probes | `_check_target` refuses other organisations' users; `ForeignKeyInjectionTests` |
| 8 | Low | Packages page not paginated; organisation dashboard admin list unbounded | Pagination audit | capped at 10 |
| 9 | Info | Test runner failed on PostgreSQL for migration-upgrade tests (`ProgrammingError` vs `OperationalError`) | PostgreSQL test run | fixed |

## 2. Isolation tests (re-executed)
| Probe | Result |
|---|---|
| Manager scoping, fail-closed with no context, cross-organisation writes refused, bulk_create/update guards | PASS |
| Org B administrator vs Org A ids on every id-bearing route family: leads (detail/edit/delete/action/lazy panel), contacts, segments, staff (detail/edit/remove/delete/toggle/credentials), jobs, deferred export download, imports (detail/map/errors/undo), holidays, requirements, roles, calling devices and privileged numbers, attendance devices/events/corrections, webhook configs by key, follow-ups, bulk actions | PASS (403/404/405, or redirect with the object verified untouched) |
| Lists, dashboard, search (by name, phone, `AA-<id>`, bare id), reports, exports (leads, contacts) never contain the other organisation's data | PASS |
| Query parameters (`org`, `organization`, `organization_id`), `X-Organization` header, session value for a non-owner, POST body organisation fields cannot switch organisation | PASS |
| Foreign-key injection: transfer lead / assign contact / bulk assign / segment add with the other organisation's ids | PASS |
| Suspended organisation: 403 for its users, others unaffected; archived: no access, not enterable, data intact, reversible | PASS |
| Import files: per-organisation directory; forged path and path outside the root refused | PASS |
| Org logos served only through an access-checked view (not a public media URL) | PASS for code path; image upload via the UI **MANUAL REVIEW: NOT RUN in browser** |
| Cache keys include the organisation; bumping one organisation's namespace leaves the other | PASS |
| Background jobs run in the organisation on their row; a job with no organisation is refused; plain threads fail closed; `start_thread` carries context; lead-sync drain runs once per active organisation and skips suspended ones | PASS |
| Management commands run once per active organisation (`--org` to limit) or in explicit platform scope | PASS |
| Unscoped access exists only in allow-listed files | PASS (CI guard) |

## 3. Platform Owner audit
| Requirement | Result |
|---|---|
| Platform Owner is a separate role (own table); `is_superuser` / `is_staff` never grant platform power | PASS (`test_staff_or_superuser_flags_alone_do_not_open_admin_or_console`) |
| Org Admin cannot become Platform Owner via request parameters, forms, staff editor, Django admin or API (`is_superuser`, `is_staff`, `platform_owner`, `org_role`, `organization` fields posted and ignored) | PASS (`PrivilegeEscalationTests`) |
| Org Admin cannot open `/platform/` (404) or Django admin (redirected to a login form that also refuses non-owners); every `/platform/` URL checked for GET and POST | PASS |
| Workspace switching: owner only, audited (actor + organisation + IP), banner shown, session value ignored for everyone else, cannot be forced by URL/header/cookie | PASS |
| Last active Platform Owner cannot be deleted/deactivated | PASS |
| No hard-coded owner password or secret in tenancy / management code | PASS (test scans the source) |
| Credentials are not logged or stored (temp password, API key) | PASS (tests assert) |
| Password reset and session handling | unchanged existing code; the existing password-reset suite passes. Session cookies are `Secure` (settings). **MANUAL REVIEW** for session lifetime policy |
| **MFA / passkey** | **NOT IMPLEMENTED.** Only mentioned as a future item in the plan. Reported as pending, not as done |
| **Login rate limiting / lockout** | **NOT IMPLEMENTED** for the web login (only attendance endpoints are throttled). Recommended before release (known issues) |

## 4. API keys, devices, n8n
| Probe | Result |
|---|---|
| Per-organisation key creates leads only in its organisation and the lead gets that organisation's prefix | PASS |
| Body fields `organization`, `organization_id`, `org` cannot override the key's organisation | PASS |
| `crm_owner` username from another organisation cannot be assigned | PASS |
| Unknown, revoked and suspended-organisation keys are refused (401); keys stored as SHA-256 only; shown once | PASS |
| Automation endpoints (followups-due, sync-health, ack) see only the key's organisation | PASS |
| Legacy `N8N_API_KEY` still works and maps to Growwex | PASS (smoke script) |
| Android device token resolves to the device's organisation; pairing code shared by two organisations is refused | PASS |
| `KM-<pk>` ids preserved and displayed from the lead's own organisation prefix; Lead Sync idempotency key uses it | PASS |
| Live Lead Sync to a real n8n | **NOT RUN** (no network/credentials) |

## 5. WhatsApp routing (task item 7)
| Probe | Result |
|---|---|
| Organisation chosen from trusted identifiers inside the event (`phone_number_id`, else WABA id; GET handshake by verify token), never from a client field | PASS |
| Signature verified with THAT organisation's app secret; B's phone signed with A's secret is rejected (403) | PASS |
| Ambiguous (payload naming two organisations' numbers) refused; unknown number discarded and audited (`webhook_unrouted`) | PASS |
| Environment-variable secrets apply to Growwex only; another organisation can never use or inherit them | PASS |
| Legacy single-organisation fallback: applies **only if** `ENGAGE_LEGACY_SINGLE_ORG_ROUTING` is on (default) AND exactly one WhatsApp configuration exists on the platform AND the event names no phone number different from the configured one AND the signature verifies | PASS |
| Fallback ends automatically when a second organisation configures WhatsApp; can be disabled now with `ENGAGE_LEGACY_SINGLE_ORG_ROUTING=0` | PASS |
| Duplicate deliveries: de-duplication keys and raw-event hashes are unique per organisation; Meta message ids stay globally unique | PASS (existing gateway suites in enforce mode + `test_duplicate_delivery_...`) |
| Live Meta webhooks | **NOT RUN** |

## 6. Residual risks (not fixed in this pass; see PHASE2_KNOWN_ISSUES.md)
Usernames and e-mails are unique across the whole platform (an e-mail already used elsewhere is rejected with a message that reveals it exists); `organization_id` remains nullable; no MFA; no login throttling; per-organisation unique constraints do not protect rows whose organisation is NULL; middleware adds one query per request.
