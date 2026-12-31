# Attendance automation — working hours, automatic End Lunch, automatic End Day

## What it does
| Feature | Where | Behaviour |
|---|---|---|
| Working hours (start, end, lunch minutes, working days, thresholds) | **Settings → Attendance → Working Hours** form (admin, `settings_manage`) | Stored in the existing `Setting` table. A blank value = the deployment default (`ATTENDANCE_*`, `ACTIVITY_LUNCH_MAX_MINUTES` env/settings). Applies from the next request; every change is written to the Audit Log. |
| Automatic End Lunch | switch in the same form | The server ends a lunch when its permitted time is up and records the **exact due moment** (never the time the job happened to run). |
| Automatic End Day | switch in the same form | Open days are ended at the working end time: `end_time` = working end, `auto_ended=True`, lunch deducted, status calculated. |
| Lunch deduction | switch in the same form | worked = (end − start) − recorded lunch. Lunch is never working time. |
| Thresholds | same form | Full-day / half-day minutes (defaults = existing 390 / 240). Measured on *worked* time. |
| Staff UI | sidebar + `/attendance/` | Status, start time, hours, scheduled end, lunch countdown, "ends automatically" confirmations, one-time lunch notice. |
| Admin monitoring | **Staff Attendance** | Cards: Total, Started, Working, **On Lunch**, Ended, Auto Ended, **Lunch Auto-ended**, anomalies. Table/detail: lunch length, worked time (lunch excluded), automation notes. The existing CSV/Excel export columns are unchanged; **Export CSV + Lunch** (`?lunch=1`) adds `Lunch (min)` and `Notes`. |

## Reliability design
* **Server-side only.** The browser countdown is display; it asks `/attendance/status/` when it hits zero. Nothing depends on it.
* **Three independent triggers, all idempotent:** (1) lazy check on every request of that staff member; (2) the scheduled command; (3) a catch-up pass when an admin opens the Staff Attendance page or export.
* **No double execution / races:** every automatic change is one guarded `UPDATE … WHERE ended_at IS NULL` (or `end_time IS NULL`) inside a transaction with row locks; the loser matches nothing. Audit rows are written only by the call that actually changed the row.
* **Missed jobs recover:** end moments come from timestamps (lunch start + permitted minutes, official working end), so a late or restarted scheduler produces identical data.
* **Frozen lunch length:** `LunchBreak.allowed_minutes` is stored when lunch starts; changing the setting later never rewrites a running or finished lunch.

## Scheduler setup
Existing job is reused (same command name, now does lunch + day):

    python manage.py auto_end_attendance

Render Cron Job: command above, schedule `*/5 * * * *` (every 5 min is plenty; every minute is fine). The old `*/15` schedule keeps working, only with up to 15 min of delay in the *dashboard before catch-up*; recorded times are exact either way. No new service, no Celery.

## Environment variables
No new variables. Optional deployment defaults (used until an admin saves Working Hours): `ATTENDANCE_TIMEZONE`, `ATTENDANCE_WORK_START`, `ATTENDANCE_WORK_END`, `ATTENDANCE_FULL_DAY_MIN_MINUTES`, `ATTENDANCE_HALF_DAY_MIN_MINUTES`, `ACTIVITY_LUNCH_MAX_MINUTES`, `ATTENDANCE_ENFORCED`.

## Migration
`0025_lunch_automation` adds two columns to `crm_lunchbreak` only: `allowed_minutes` (nullable) and `auto_end_notice_seen` (default false). Additive, no data rewrite, no table lock concerns. `python manage.py migrate` (already in `build.sh`).

## Defaults after deploy (nothing changes silently)
* Working hours, lunch minutes, thresholds, weekly off: identical to before until an admin saves the form.
* Automatic End Day: ON (this was already the behaviour). Automatic End Lunch: ON (new). Lunch deduction: ON (new — requested rule). Switch any of them off in Settings → Working Hours.

## Known limitations
* One lunch per staff member per day and one attendance record per day (existing data model). "Multiple sessions" are not supported.
* The project has no organization/tenant model; settings are company-wide (the existing `Setting` store). Multi-organization support would need a tenant model first.
* Lunch deduction changes worked time for days that include lunch, so a borderline day can fall into a lower class than before. Past records are never recalculated; only new/corrected days use the rule.
* If an admin changes the working end time, still-open days use the new end.
* Automatic End Day OFF: a day left open blocks the next Start Day (message shown) until the staff member ends it or an admin corrects it.
* A lunch started before this release has no stored permitted length; the current setting is used for it.
* Browser notification of the automatic end appears on the next page load/poll (no push notifications).
