# Kota Money Caller + CRM — real-call sync failure: root cause & delivery report

## 0. Status at a glance
| Item | State |
|---|---|
| Django CRM fix (code, migration, tests) | **Done.** 745/745 tests pass (709 original + 36 new) with the project's own `settings_test`. |
| Android app fix (engine, worker, diagnostics, service) | **Code done & verified without Gradle:** 58/58 JVM tests, whole module type-checks against real Android 34 SDK. |
| **Release APK** | **NOT built.** My sandbox cannot reach Gradle / Google Maven / Maven Central. Build it yourself (steps in §7). |
| On-device test, real test call → CRM | **NOT done** — needs your phone and server. Checklist in §9. |
| Acceptance criterion "real test call reaches the correct staff account" | **Unverified by me.** |

## 1. Investigation — what I traced
Android: call detection (`CallStateReceiver`/`TelephonyMonitor`/`LiveCallTracker`) → `CallLogSyncWorker` → `ApiClient` → `POST /api/calling/sync/` → `crm/calling_api.py` → `CallRecord`/Activity/status. Plus pairing, monitor service, diagnostics, manifest, Gradle.

## 2. Root causes
### Confirmed (reproduced or read directly in the code)
1. **Read timeout.** Screenshot `Reason: timeout / HTTP: —` = server accepted the connection but did not answer in 20 s. Status poll to the same server works ("last CRM contact 0 min"), so the server is awake; the *sync endpoint* is slow.
2. **813 DB queries per 400-event batch** (measured on the original code) — per-event lead + contact lookups and per-event activity inserts. New code: **20**.
3. **Server crash on answered outgoing calls to Leads** — `Lead.STATUS_CONTACTED` does not exist. Reproduced on the untouched original: 1st request **HTTP 500** (CallRecord already committed), retry returns 201/"skipped", lead stays `new`, timeline entry lost forever.
4. **Non-atomic side effects**: record insert committed before timeline/status work; a killed worker left calls half-processed and the retry skipped them.
5. **Poison events**: one malformed event (non-numeric duration, non-object, long id, huge timestamp) 500'd the whole batch → phone retries it forever.
6. **Same first batch re-sent forever**: checkpoint only moved on success; plus WorkManager back-off up to 5 h ⇒ `Last automatic sync: never`.
7. **Silent loss**: checkpoint jumped to batch max after any 2xx; `errors` ignored; HTML-200 counted as success.
8. **Running upload cancelled** by new triggers (`REPLACE`); Sync Now could run in parallel with the automatic run.
9. **Main-thread query** over ~70k call-log rows on every screen open (ANR risk on an old phone).
10. **Monitor tick** caught only `Exception` ⇒ one `Error` stops its schedule permanently; the screen also showed normal CPU-sleep silence as "not responding".
11. **Customer phone numbers written to server logs**, 400+ lines per request.

### Suspected / unproven contributing factors
* The 69,564 backlog is most likely the **whole call history** uploaded after (re)pairing: unpairing clears all prefs including the checkpoint, and the first sync starts from 0. (Inferred from code; not proven.)
* Render plan / cold start / gunicorn `--timeout`: the repo has no start command, so I cannot tell. Free-tier idle sleep makes the first request 30–60 s.
* The phone is Xiaomi (the app's Xiaomi hint appears); its Android version is unknown — the new diagnostics screen prints make/model/Android/API.
* Battery optimisation and MIUI Autostart are **not** the main fix (you already set "No restrictions"); they only affect how often the app is *woken*, not whether a sync that gets run succeeds.

## 3. Business-rule finding needing your decision
`Lead` has no "Contacted" status, so **leads have never auto-moved New→Contacted**. The fix stops the crash and leaves lead status alone (same net result as production); **Contacts still move** New→Contacted on an answered outgoing call. To make leads move, add a real `Lead.STATUS_CONTACTED` (+ Sheet colour / n8n mapping / UI): the existing rule then applies automatically. Ignored / duplicate / rejected / unconfirmed events change nothing (tested).

## 4. File-by-file changes
**CRM (`kota_money_crm_updated_backup`)**
* `crm/calling_api.py` — `sync_calls` rewritten (bulk lookups, one transaction + device row lock, per-event accounting, v2 reply, validation, sanitised single-line logging).
* `crm/models.py`, `crm/migrations/0022_call_sync_match_indexes.py` — 2 composite indexes.
* `crm/tests_calling_sync.py` — 36 new tests. `docs/CALL_SYNC_FIX.md` — guide.
* Unchanged: pairing/revocation/auth, analytics, privileged-number rule, status rule, settings, other routes/templates, `settings_test.py`.

**Android (`KotaMoneyCaller_android_v1.2_sync_fix`)** — new: `SyncModels.kt`, `SyncEngine.kt`, `SyncResponse.kt`, `SyncTexts.kt`, `AndroidSyncAdapters.kt`, `SyncDiagnostics.kt`, `OemSetup.kt`, tests (`SyncEngineTest`, `ServerReplyTest`, `BackoffJitterTest`, `SyncTextsTest`), `verification/`. Modified: `CallLogSyncWorker.kt` (rewritten), `ApiClient.kt` (raw capped POST; old `syncCalls` removed), `EventStore.kt` (separate `kota_sync.db` retry table; main DB untouched), `Prefs.kt` (checkpoint `commit()`, diagnostics keys), `Backoff.kt` (jitter), `MonitorHealth.kt` (IDLE), `ActivityMonitorService.kt` (tick never dies; wakes check-in), `ActivityPrefs.kt`, `ActivitySetupController.kt`, `MainActivity.kt`, `LiveCallTracker.kt`/`CallStateReceiver.kt` (last detected call), `BootReceiver.kt`/`ActivityBootReceiver.kt`, `AndroidManifest.xml` (`<queries>` only), `activity_main.xml`, `build.gradle.kts` (version 3 / 1.2, test-scope org.json), `BackoffAndHealthTest.kt`.

## 5. Tests actually run
* Django: original **709 OK**; modified **745 OK**; `makemigrations --check` clean; `manage.py check` clean. New tests cover: small + **69,564-event** backlog (140 batches), replay after lost response, duplicates (same request / across requests), commit-failure rollback + retry, lost insert race, 36 malformed-event cases, 401 / revoked / revoked-mid-request / inactive staff, ownership, privileged numbers, number formats, status rule (every direction×status), bounded response, bounded query count, log privacy, index presence.
* Android JVM: **58 OK** (42 new/extended + 16 pre-existing) — see `CALL_SYNC_FIX_ANDROID.md`.
* Cross-language: real Django replies parsed by the Kotlin parser, v2 invariant holds.
* Not run: Gradle/APK, instrumented, on-device, live server, load test against production (none attempted, by design).

## 6. Remaining limitations
No APK / on-device verification; AndroidX stand-ins used for the type-check (not the real libraries); API-level behaviour on your phone's actual Android version unverified; older-code SDK_INT guards read but not exhaustively audited; Android can still pause the app (design catches up from the checkpoint rather than promising uptime); outgoing-number capture limits on old Android versions unchanged; first drain of a huge backlog still takes minutes–tens of minutes; the history upload being mostly "ignored" by the server is unchanged.

## 7. Install on the staff phone (preserves pairing & data)
See `CALL_SYNC_FIX_ANDROID.md` §Install. Short: deploy server first → build release **signed with the same key** as the installed app (versionCode 3) → install **over** it (`adb install -r`) → **never uninstall / clear data / Unpair** → open once, watch the counter fall.

## 8. Safe Django deployment (Render)
Back up Postgres → deploy (`build.sh` runs `migrate`; 0022 = two `CREATE INDEX`, seconds) → confirm migration line in deploy log → confirm old app still syncs (`[CALLING API] Sync ok …` in logs) → then ship the new app. Check/raise gunicorn `--timeout` (suggest 60) — I could not see your start command.

## 9. Verification checklist (calls reach the right staff account)
1. Phone diagnostics: permission Granted; "sync running" / progress moving; "Last server acknowledgement" updating; "Last failure: none…".
2. Render logs: `[CALLING API] Sync ok device=<id> staff=<id> … created=…`; `staff` = Parul's user id.
3. Shell queries in `docs/CALL_SYNC_FIX.md` (record counts, no cross-staff leads/contacts).
4. Place a real call from the staff phone to a lead/contact assigned to her; within ~10 s a `CallRecord` + `Outgoing call — …` timeline entry appears; a Contact moves New→Contacted if answered.
5. Replay safety: press **Sync Now** twice — second shows 0 created.
6. Revocation: revoke the device in CRM admin → next sync shows "Re-pairing needed: YES"; nothing is written.

## 10. Rollback
Server: redeploy previous commit (optionally `migrate crm 0021` to drop the two indexes; no data change). App: rebuild previous source with versionCode ≥ 4 (Android refuses lower-versionCode installs); local data stays compatible (`kota_activity.db` unchanged at v1; the retry table is a separate file the old build ignores).

## 11. Process note (full disclosure)
Early on I mistakenly overwrote the project's existing `kota_money/settings_test.py` in my *working copy* (I thought it was missing); I restored it byte-for-byte and re-ran everything with it. Until then my runs used a substitute lacking its `.invalid` n8n-webhook safeguard; my sandbox cannot resolve your n8n host, so nothing could have been sent. Later I also briefly mis-routed two `EventStore` functions to the wrong database; caught, fixed, and now mechanically checked (every function ↔ its table).
