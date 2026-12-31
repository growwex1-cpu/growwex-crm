# Lead-sync queue delay, "Server Busy" and error pages

## 1. Root cause of "oldest due lead-sync event has waited 26 min (pending=1)"
Established from the code (no production logs were available to me; see "Confirm it" below).

* The queue itself is sound: durable table, one pending + one processing event per lead (DB constraints), idempotency key
  `lead-KM-<id>`, back-off 1/5/15/60/180 min, six attempts, stale-"processing" recovery.
* **Nothing was scheduled to drive the retries.** The repo has no Render worker/cron definition (`build.sh` only builds). The only
  drain was a daemon thread started after a lead is *saved* (`schedule_drain`). If the first send failed (n8n cold/slow/500), the
  event was re-queued with a 1-minute back-off and then **nobody woke up to retry it** until some other lead happened to be saved
  (a thread also dies on a gunicorn restart / Render sleep). `process_lead_sync --loop` existed but nothing ran it.
* The dashboard text blamed "worker and n8n" for every delay, and there was no worker heartbeat to tell them apart.

**Confirm it on your server** (Render Shell on the web service):
`python manage.py process_lead_sync --status` then look at the event: `attempts=0` = never tried (nothing drained it);
`attempts>=1` + `last_error` = tried, failed, never retried. Running `python manage.py process_lead_sync` once drains it.
Also check Settings -> Integrations: if Lead Sync is **disabled**, events wait on purpose (the dashboard now says so).

## 2. What changed (queue)
| Area | Change |
|---|---|
| Worker | `process_lead_sync --loop` hardened: heartbeat each pass, a crashed pass is logged and the loop continues, SIGTERM finishes the event in flight then exits, default interval 15 s |
| No-worker safety net | `lead_sync.kick_if_stalled()` (called after web requests, max 1 check / 30 s / process): if events are due and no drain was seen for 60 s it starts ONE off-request drain thread. Needs no extra service |
| Pass budget | one pass stops after `CRM_LEAD_SYNC_PASS_SECONDS` (50 s); remaining events stay queued; each event has its own back-off, so one failure never blocks other leads |
| Failed events | never auto-deleted: `--prune-days` now removes only success/skipped; permanent failures are reported on the dashboard and can be re-queued with `--requeue-failed` |
| Errors | URLs/secret path tokens are redacted before being stored on the event/lead (done earlier for webhooks) |
| Dashboard | Pending / Processing / Retrying / Completed 24 h / Gave up 7 d / Oldest due / Last successful / Last failed / Worker heartbeat / n8n connectivity, plus one status: Healthy, Workflow off, **Worker stopped**, **n8n unreachable**, Events retrying, Queue delayed. n8n is blamed only when a worker is running AND recent deliveries failed (or the breaker is open), never because an event is pending |

## 3. Render
1. **Web service -> Start Command** (bounded concurrency; recycles workers to cap memory):
   `gunicorn kota_money.wsgi:application --workers 2 --threads 4 --timeout 60 --graceful-timeout 30 --max-requests 1000 --max-requests-jitter 100 --access-logfile -`
   (keep Health Check Path `/healthz/`). If your instance has < 1 GB RAM keep `--workers 2`.
2. **New -> Background Worker**, same repo/branch, Build `pip install -r requirements.txt`, Start
   `python manage.py process_lead_sync --loop --interval 15`. Copy the web service's environment variables (Environment Group).
   Cost: a paid instance (cheapest paid type). **Optional**: without it the web fallback above still drains, but only while the web
   service is awake (Render free web services sleep).
3. Optional env: `CRM_LEAD_SYNC_PASS_SECONDS`, `CRM_LEAD_SYNC_KICK_SECONDS`, `CRM_LEAD_SYNC_INLINE_CREATE=1` (revert to the old wait-for-n8n create).
No migration is needed for this change set. Postgres connections: web 2x4 threads + worker 1; fine for any paid Postgres plan.

## 4. "Server Busy" investigation (Phase 7)
Findings from the code:
* **A real request-path bottleneck existed:** Add Lead / Convert Contact called n8n synchronously (`send_lead_to_n8n`, timeout 3 s
  connect + 15 s read). With 2 gunicorn workers a slow n8n could hold both for ~18 s per submit -> queueing -> "Server Busy"/502.
  **Fixed:** the request now only saves and queues; delivery is off-request. Message: "...automation sync is pending and runs in the
  background." `CRM_LEAD_SYNC_INLINE_CREATE=1` restores the old behaviour.
* The drain thread runs off-request and holds one DB connection (closed on exit); a lock bounds it to one per process.
* Existing protections kept: admission control for HEAVY read-only routes, export concurrency cap, per-integration circuit breaker, bounded HTTP timeouts.
* Added: `RequestContextMiddleware` -> request id on every request, header `X-Request-ID`, and `rid=<id>` on every log line; DB
  OperationalError/InterfaceError (too many connections, dropped connection) -> proper 503 page instead of a blank 500; 5xx responses logged once with route/duration.
* **Not verified (no production access):** CPU/RAM, Render restarts, slow PostgreSQL queries, lock contention, overloaded dashboard
  queries. The Operations dashboard already reports load/memory/PG connections/lock waits and samples slow SQL shapes; I changed no
  queries without evidence. To correlate an incident: grep the Render logs for the id shown on the error page (`rid=<id>`), for
  `slow request id=`, `database unavailable`, `lead sync`; compare with Operations -> Lead sync status at that time.
* Whether queue processing contributed to *your* incidents cannot be proven from the repo; the synchronous create path is the one
  code path where it could (n8n slowness -> held web workers).

## 5. Error pages (Phase 8)
`templates/errors/service_unavailable.html` (standalone: no DB/session/context processors; design tokens inlined) via
`crm/error_views.py`. 503 (Retry-After 30) for overload/export caps/admission control/DB outage; branded 500 via `handler500`.
Browsers get the page; JSON/AJAX callers get JSON; other clients keep plain text. Try Again = plain GET link to the same URL; after a
failed POST it goes back to the form (browser keeps the typed data) and nothing is re-submitted automatically; for POST the page
asks the user to check the change was saved. Reference id shown. 404/403 unchanged. 502/504 produced by Render's proxy before Django
cannot be styled by the app.
