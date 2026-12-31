# Growwex Caller API v3 (additive to call-sync v2)

Base: `/api/calling/v3/`. **`/api/calling/sync/` (v2) is unchanged** — same request, same response, same idempotency. The only addition on the sync path
is a best-effort, savepoint-guarded hook (`crm/calling_api._link_attempts`) that links new calls to the attempt that started them; a failure there never fails a sync
(tested).

All endpoints: `Authorization: Bearer <device token>` (the organisation is derived from the token only), JSON in/out (upload is multipart),
`Cache-Control: no-store`, per-device rate limit (HTTP 429 + `Retry-After`), generic 500 body, no phone numbers / tokens / transcripts / audio in logs.
Every read is scoped to the **paired staff member**: a lead is visible only if `assigned_to` is that person, a contact only if `current_assigned_to` is that person
(`reference_by` never grants access), and never across organisations.

| Method & path | Purpose | Notes |
|---|---|---|
| `GET capabilities/` | what the server accepts | recording switch/readiness, disclosure text+version, size limit, retention, AI flags. No secrets. |
| `GET lookup/?phone=` | caller ID + pending follow-up | `match`: `lead` \| `contact` \| `unknown`; 400 for unusable numbers; number never echoed. |
| `GET followup/?phone=` | only the follow-up block | pending, dated, non-terminal follow-ups only. |
| `POST events/` | call started / ringing / ended | idempotent by `client_event_id` (≤64 chars); snapshots the pending follow-up; `ended` sets `ended_at`. |
| `POST consent/` | recording consent granted / withdrawn | `granted` bool + `disclosure_version`; outdated text → 409 `disclosure_outdated`; repeats add nothing. |
| `POST recordings/` | multipart upload | fields `external_call_id, file, sha256, duration_seconds, mime_type, source, customer_informed`. Refusals: `recording_disabled`, `consent_required`, `customer_not_informed`, `invalid_source`, `invalid_mime`, `not_audio`, `checksum_mismatch`, `too_large`, `call_not_synced` (404, retry after sync). Idempotent per (call, sha256). |
| `GET recordings/<id>/` | metadata (never audio) | own recordings only. |
| `POST transcripts/` | transcript produced on the device | needs active consent; idempotent per call. |
| `GET call-status/?external_call_id=` | association + AI status + summary | own calls only; `ai_status`: none/pending/processing/done/failed/skipped. |

`lookup` response (example):
```json
{"success":true,"match":"lead","id":7,"display_id":"KM-1025","name":"Rahul Sharma","requirement":"Personal Loan","assigned_staff":"Parul",
 "status":"new","status_label":"New","interest_label":"Interested","last_followup_at":"2026-12-16",
 "followup":{"date":"2026-12-18","time":"11:30","purpose":"Discuss personal loan eligibility and pending documents.","status":"pending"},
 "multiple_matches":0}
```
**Matching is deterministic**: lead beats contact; among several leads the newest wins, among several contacts the highest id; `multiple_matches` tells the UI how many other
records share the number. Owner/privileged numbers are reported as `unknown`.

## Web endpoints (session auth, CSRF)
`POST /calls/attempt/<lead|contact>/<id>/` (Call / WhatsApp intent), `GET /leads|contacts/<id>/calls/` (history panel with filters + pagination),
`GET /calls/recordings/<id>/audio/` (authenticated playback, HTTP Range, `?download=1`), `POST /calls/recordings/<id>/delete/`, `GET /calls/<id>/transcript/`,
`POST /calls/<id>/summary/` (correction), `GET|POST /calling/smart-settings/` (admin).

## Rate limits (per device, per minute; override with `SMARTCALL_RATE_LIMITS`)
lookup 90 · events 120 · consent 20 · status 120 · upload 20 · transcript 30. Counters live in the database (`SmartCallRateBucket`), so all web instances share them.
