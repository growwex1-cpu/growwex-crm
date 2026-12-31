# Call-sync fix — Django side (`POST /api/calling/sync/`)

## What was wrong (confirmed in this code base)
| # | Defect | Evidence |
|---|--------|----------|
| 1 | ~2 DB queries **per event** (lead lookup, contact lookup) + 1 insert per matched event. A 400-event batch = **813 queries** (measured on the original code). Slow DB latency × 800 ≈ the phone's 20 s read timeout (`Reason: timeout`, `HTTP: —`). | `crm/tests_calling_sync.py::WorkPerBatchIsBounded` prints before/after. Now **20**. |
| 2 | `Lead.STATUS_CONTACTED` **does not exist** (only `Contact.STATUS_CONTACTED`). Any *answered outgoing call* matched to a Lead raised `AttributeError` **after** the CallRecord was committed → HTTP 500, no timeline entry, no status change; the phone's retry then saw the call as an already-synced duplicate. | Reproduced on the untouched original (first request 500, retry 201/"skipped", lead still `new`). |
| 3 | Records were committed first, side effects (timeline, status) ran afterwards, outside the transaction. A killed worker (gunicorn timeout/deploy/OOM) left calls stored without their timeline, and the retry skipped them forever. | Code reading + test `test_failure_after_insert_rolls_everything_back_then_retry_succeeds`. |
| 4 | One malformed event (`duration_seconds:"abc"`, non-object, 400-char id, out-of-range timestamp → `OSError`) raised an exception → whole batch 500 → phone retries the same poison batch forever. | `MalformedEvents` tests. |
| 5 | Per-event INFO logging, including the **customer's normalised phone number**, 400+ lines per request. | `LogPrivacy` test. |

## What changed
* `crm/calling_api.py` — `sync_calls` rewritten (helpers `_validate_event`, `_match_targets`, `_apply_sync`, `_timeline_and_status`). Other endpoints untouched.
  * One query for existing external ids, **one for leads, one for contacts** for the whole batch (same matching rules: assigned to *this* staff only; lead beats contact; newest lead / highest-id contact wins; deleted contacts ignored; privileged numbers excluded).
  * Everything in **one transaction**; the device row is locked (`SELECT … FOR UPDATE` on Postgres) so two syncs of the same device serialise and "which rows did *this* request insert" is exact (no double timeline/status on racing duplicates).
  * Duplicates inside one request and across requests are `skipped`; a lost unique-constraint race is `skipped`, never `created`.
  * Bulk timeline entries (savepoint: a timeline failure never fails a sync — unchanged rule).
  * Device revoked mid-request → 401, nothing written.
  * Unexpected failure → JSON 500 with a generic message (no internals); the whole batch rolls back, so the phone's retry is safe.
  * One INFO summary line per request; **no phone numbers, tokens or event bodies** are logged.
* `crm/models.py` + migration `0022_call_sync_match_indexes` — two composite indexes: `Lead(assigned_to, phone_normalized)`, `Contact(current_assigned_to, phone_normalized)`. Migration only adds indexes; no old migration touched.
* `crm/tests_calling_sync.py` — 36 new tests.
* `kota_money/settings_test.py` — **unchanged** (identical to the original).

## API contract (v2, a strict superset of v1 — old Android builds keep working)
Request unchanged. Response `201`:
```
success, created, skipped, ignored, errors   # v1 fields, same meaning
api_version: 2
received, ignored_detail{no_phone,privileged,unassigned}
errors[]  (≤50) = {index, external_call_id, code, error}     # never echoes the event / phone number
error_count                                                  # true count
rejected_ids[]    # external ids that can never succeed (invalid payload)
failed_ids[]      # reserved, always [] (a transient failure fails the whole request with 5xx and rolls back)
server_ms
Invariant: created + skipped + ignored + error_count == received
```
Validation now rejects (as `errors`, not a crash): non-object events, missing/oversized `external_call_id`, missing / ≤0 / pre-2000 / out-of-range `started_at`, non-numeric `duration_seconds`.

## KNOWN GAP needing your decision (not changed)
`Lead` has **no "Contacted" status**. The old code tried to set one and crashed, so *leads have never auto-moved New→Contacted in production*. The guard in `_timeline_and_status` now leaves lead status alone (exactly what production always ended up with) and **Contacts still move New→Contacted** on an answered outgoing call. If you want leads to move too, add a real `Lead.STATUS_CONTACTED` (plus its Sheet colour / n8n mapping / UI) — the existing rule then applies automatically, no further code change.

## Observed, deliberately not changed
* `bulk_create` skips the `CallRecord` post_save signal (`staff_activity.reconcile_calls`) — this was already true of the old code.
* The server discards events for numbers not assigned to the staff member, so the phone uploads its whole history only for most of it to be ignored. A "skip history older than N days after pairing" option would cut that, but discards data, so it is your call.
* Render start command is not in the repo. Recommended: `gunicorn kota_money.wsgi --workers 2 --threads 2 --timeout 60` (check what you run today). On Render's free tier an idle service sleeps and the first request can take 30–60 s.

## Deploy (Render)
1. **Back up** the Postgres database (Render dashboard → database → Backups, or `pg_dump`).
2. Deploy this code. `build.sh` already runs `migrate`; migration 0022 does two `CREATE INDEX` (brief write lock on `crm_lead`/`crm_contact`; seconds at this size). Prefer a quiet time.
3. Watch the deploy log: `Applying crm.0022_call_sync_match_indexes... OK`.
4. Smoke test: the **existing** app (old build) still syncs — its next call-log sync must log `[CALLING API] Sync ok … ms=…`.
5. Deploy the server **before** installing the new app (the new app also works with the old server, but the old server is what has the 500 bug).

## Verify calls reach the right staff account
Render logs: search `[CALLING API] Sync ok` → shows `device=<id> staff=<id> received/created/skipped/ignored/rejected ms`.
Django shell (`python manage.py shell`):
```python
from crm.models import CallDevice, CallRecord
d = CallDevice.objects.select_related("staff").filter(staff__first_name__icontains="parul").first()
print(d.pk, d.staff_id, d.is_active, d.last_seen)
qs = CallRecord.objects.filter(staff=d.staff).order_by("-started_at")
print(qs.count()); print(list(qs.values("started_at","direction","status","duration_seconds","lead_id","contact_id")[:5]))
# no record for this staff may point at someone else's lead/contact:
print(qs.exclude(lead__assigned_to=d.staff).exclude(lead__isnull=True).count(), qs.exclude(contact__current_assigned_to=d.staff).exclude(contact__isnull=True).count())  # both 0
```
Make one real call from the staff phone to a lead assigned to that staff member, wait ~10 s, and confirm the new `CallRecord` and the Activity entry `Outgoing call — …`.

## Rollback
Redeploy the previous commit. Migration 0022 is harmless to leave; to remove the indexes: `python manage.py migrate crm 0021`. No data is changed by this release.
