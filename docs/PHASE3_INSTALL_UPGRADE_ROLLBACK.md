# Phase 3 — install, upgrade and rollback

Nothing here touches production, GitHub `main` or Render. Do it on a copy first.

## 1. CRM (local rehearsal, Windows PowerShell)
```powershell
cd growwex-crm
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:DJANGO_SETTINGS_MODULE = "kota_money.settings_test"
python manage.py check
python manage.py makemigrations --check --dry-run          # expect: No changes detected
python manage.py test --noinput                             # full suite
python scripts/tenancy/guard_forbidden_patterns.py          # expect: tenancy guard: OK
```
## 2. Upgrade a staging copy of the database
```powershell
# back up first (Postgres example)
pg_dump $env:DATABASE_URL -Fc -f growwex_before_phase3.dump
python manage.py migrate --plan                              # shows crm.0034 (if not yet applied) then crm.0035_smart_calling
python manage.py migrate
```
`0035` only **adds** tables (`CallInsight`, `CallAttempt`, `RecordingConsent`, `CallRecording`, `CallTranscript`, `CallSummary`, `CallAudit`, `SmartCallRateBucket`); no existing row or column is altered, `CallRecord` keeps its exact shape.
## 3. Configure (all optional; features stay off until enabled)
Set in the environment (see `.env.example`): `RECORDING_ENCRYPTION_KEYS` (generate a key as shown there), `CALL_AI_PROVIDER`/`CALL_AI_API_KEY`, `CALL_STT_API_KEY`. Then, as an admin: **Calling → Smart calling** → enable AI summaries / recording, set retention.
Schedule: `python manage.py process_call_ai --loop` (worker) and `python manage.py purge_call_recordings` (daily).
## 4. Android
Build with the GitHub Actions workflow (or Android Studio + JDK 17). Install **over** the existing app (same `applicationId`, same signing key) — pairing is preserved. Open it once; allow notifications; optionally grant the call-screening role.
```powershell
adb install -r app\build\outputs\apk\debug\app-debug.apk    # test phone only
```
## 5. Rollback
* **App:** install the previous v1.2.1 APK over it (same key). Smart-calling preferences are ignored by the old app.
* **CRM code:** redeploy the previous commit. The new tables are unused by old code and can stay.
* **Database (only if you must remove the tables):** `python manage.py migrate crm 0034` (reversible; drops only the Phase 3 tables — recordings' *metadata, transcripts, summaries and audit rows are lost*; delete or keep the encrypted objects under the `recordings/` storage prefix separately). Restoring the pre-upgrade dump is the safest full rollback.
* **Switch features off without code changes:** Smart calling settings → untick AI and recording; unset the provider keys.
