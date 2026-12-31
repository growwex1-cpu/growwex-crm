# Phase 3 — known limitations and genuine pending blockers

## Not verified (could not be, in the build environment)
1. **Android APK build (debug/release) was not executed.** The sandbox has no Android SDK/Gradle and no network route to Google/Maven. Delivered instead: source, a GitHub Actions workflow (`.github/workflows/android-build.yml`) and local checks. Signing secrets (`GROWWEX_KEYSTORE_B64`, `…_PASSWORD`, `…_KEY_ALIAS`, `…_KEY_PASSWORD`) are yours to provide — a release APK needs them.
2. **No real-device verification** of call screening, caller-ID notifications, outgoing detection, file picker or recording upload (see `ANDROID_COMPATIBILITY_REPORT.md` checklist).
3. **No live AI/STT provider was called** (no credentials, by rule). Providers are exercised through mocked HTTP in tests; the first real run needs a short smoke test with your key.
4. Android type-check was done against an **API 23** jar plus stubs: errors were examined only for logic; references to API 24–34 classes (`RoleManager`, `CallScreeningService`, `NotificationChannel`…) are unverified until the real build.

## By design (platform / policy limits)
* Android does not allow apps to record call audio (10+) or draw on the system call screen. The app attaches files from the phone's own recorder; the caller card is a notification.
* Outgoing card **before** the call needs the dialed number: only available on Android 7–9 (`PROCESS_OUTGOING_CALLS`) or with the call-redirection role (10+). Otherwise the card appears only when Android exposes the number; the call itself is always synced.
* WhatsApp: the button opens the chat via `https://wa.me/<number>` (WhatsApp has no public deep link that starts a call). It is recorded as "chat opened", never as a call; WhatsApp calls are not in the call log and are not synced. Numbers without a clear country code are not guessed (button disabled).
* Call/WhatsApp buttons use `tel:` / `wa.me`; on desktop the browser/OS decides the handler.
* Only **one** pending follow-up exists per lead/contact in this CRM (history lives in the timeline), so "which follow-up" = that pending one; completed / terminal ones are never shown.
* Staff-specific matching is preserved: calls/lookups for numbers not assigned to the paired staff member are ignored/unknown. Changing that needs an explicit business rule.
* Recordings are encrypted in application memory (Fernet) and capped at 25 MB each (configurable); Range playback decrypts the whole file per request.
* Rate-limit counters are DB-backed (shared across instances) but fixed-window, so a burst at a window boundary can briefly exceed the nominal limit.
* AI summary worker is a management command: running it continuously (Render Background Worker) or by cron is a **deployment step not performed here**.
* Retention purge likewise needs a daily cron; until scheduled, nothing is deleted automatically.
* Event reporting from the phone (`events/`) is best-effort: if the phone is offline at call start the follow-up snapshot is not recorded for that call.

## Needs your approval / action (external owner)
* Merging the Phase 3 migration `crm/0035_smart_calling` **also applies the existing, still-unapproved `crm/0034_tenancy_per_org_uniques`** (Django applies migrations in order). Follow `PHASE2_KNOWN_ISSUES.md` (rehearse 0034 on a production copy) before deploying Phase 3.
* Legal review of the recording notice and retention period (see `RECORDING_CONSENT_AND_PRIVACY.md`).
* Choosing/contracting the AI + STT providers and setting their keys and `RECORDING_ENCRYPTION_KEYS` in Render.
* Adding the worker/cron services and the Android signing secrets.
