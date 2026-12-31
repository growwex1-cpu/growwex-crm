# Final verification report - Growwex CRM upgrade

**Headline: runtime verification could NOT be completed.** The verification sandbox has no network and no Django, so the
Django suites, migrations, collectstatic, the running application, browsers and every external service (Google Sheets,
n8n, Gmail) could not be exercised. Nothing below is marked PASSED unless it was actually executed here, and the
"what it proves" column says how far each result goes. **Do not deploy on the strength of this report alone**: run the
BLOCKED items in staging first (commands in section 5).

Evidence files: `docs/test_reports/` (raw output of each run).

## 1. PASSED (executed in this sandbox)
| # | Check | What it proves | What it does NOT prove |
|---|---|---|---|
| P1 | `py_compile` on all Python files; undefined-name scan; JS syntax | No syntax errors or missing imports | Runtime behaviour |
| P2 | `scripts/static_consistency_check.py` | Every `{% url %}` / view / static file exists; migrations 0001-0030 form one chain; model fields match migration 0028; migration 0030 permissions == `permissions.py` | That Django accepts the migrations (`makemigrations --check` not run) |
| P3 | `tests_standalone` - 37 tests | Field validation, search, sheet-row building, seed data vs flyer, token hashing, HMAC (incl. a cross-language vector), **migration 0029 logic** | Django integration |
| P4 | Migration 0029 `forwards()` executed against an in-memory ORM stand-in (5 tests, part of P3) | Seeds 6/44/50 once, idempotent, keeps admin edits, links leads only on exact name / unique alias, never changes requirement text, **verifies no e-mail, touches no staff row** | Behaviour on a real database |
| P5 | Python vs JavaScript requirement search | 1144 scores + 26 rankings identical | Browser UI |
| P6 | `scripts/test_n8n_workflows.js` - 59 checks | Real Code-node JavaScript of all 5 workflows run in Node: normalisation, legacy payload fallback, tab sanitising, formula-injection guard, notification dedupe, HMAC verify / tamper / stale / replay / link allow-list, escaping, reminders, health, error de-dup; structure + reachability; the original workflow's credentials / webhook / URLs / retry settings are preserved | n8n's own node execution |
| P7 | Apps Script vs a mock spreadsheet - original test + 15 multi-tab tests | Per-tab colouring (green/red/yellow), purge safety, `setupTabs` idempotent and data-safe, legacy call still works | A real Google Sheet / Apps Script runtime |

## 2. FAILED
No product test failed in the final runs. During the work, two defects were **found and fixed**:
* Formula-injection guard let `-2+3` through (found by my own test) - fixed in the workflow generator.
* My migration-0029 test stand-in mis-handled one model (a harness bug, not a product bug) - fixed.

## 3. Defects found by review and fixed in this phase
1. **Migration 0029 auto-verified existing staff e-mails** - removed as instructed. Existing accounts stay unverified; use the owner's verification link, an admin attestation, or the new `manage.py verify_staff_emails` (list / `--send` / `--attest`). Consequence: Forgot Password does not work for existing staff until their address is verified.
2. `email_verify` was missing from the load-shedding "critical routes" list - added.
3. `auth_tokens.client_ip(None)` would crash when called from a management command - fixed.
4. Stale comments/docs about grandfathering corrected.

## 4. BLOCKED (could not run here - reason)
| # | Requested check | Reason |
|---|---|---|
| B1 | Install project dependencies | No network; `pip` finds no distributions |
| B2 | 101 new Django tests (now 103 with 2 migration tests) | Django not installable |
| B3 | Existing regression suite | Same |
| B4 | `manage.py check`, `makemigrations --check`, `migrate` on a copy of the existing DB | Django missing; **no database copy was provided** |
| B5 | `collectstatic` | Django missing |
| B6 | Run the app: login, Create Lead, dynamic fields, admin config, reports | Django missing |
| B7 | Mobile layouts (320 / 375 / 768 / 1024 px) | No browser |
| B8 | Test spreadsheet: tabs, colours, duplicates, category moves | No Google access (mock-only coverage in P7) |
| B9 | n8n: webhook Header Auth, `crypto` availability in the Code node, retries, error workflow, Google Sheets `handlingExtraData` option | No n8n instance |
| B10 | Password reset end-to-end with a real mailbox | No n8n, Gmail or running CRM |

## 5. NOT TESTED (no coverage of any kind)
Performance and load; real WhatsApp sending; Hindi text rendering; accessibility (screen reader / keyboard in the combobox); behaviour with PostgreSQL specifics; concurrent double-submit race on `create_token`; email deliverability / spam placement.

## 6. What to run in staging (a copy, never production)
```
pip install -r requirements.txt
python manage.py check
python manage.py makemigrations --check --dry-run     # must report "No changes detected"
python manage.py test crm --settings=kota_money.settings_test
# on a COPY of the production DB (restore a dump into a scratch database):
DATABASE_URL=<scratch db> python manage.py migrate
DATABASE_URL=<scratch db> python manage.py collectstatic --noinput
python manage.py verify_staff_emails
```
Then the smoke test in `UPGRADE_DEPLOYMENT.md` section 4, a phone-width browser check, one lead per category on a test spreadsheet, and the password-reset flow with a test mailbox. If `makemigrations --check` reports changes, the hand-written migration 0028 differs from the models: send me the diff and I will correct it.

## 7. Production safety
No production database, spreadsheet or n8n instance was touched or deployed to. The previously delivered `Growwex_CRM_upgraded.zip` is preserved unchanged; this phase produced `Growwex_CRM_upgraded_v2.zip`.
