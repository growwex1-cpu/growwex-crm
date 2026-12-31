# Phase 3 — Android compatibility report (Growwex Caller 1.3.0, minSdk 24 / targetSdk 34)

**Verification status:** logic unit-tested on a JVM; source type-checked only partially (no Android SDK in the build environment); **nothing below has been run on a real device or emulator.** "Expected" means derived from Android documentation, not observed.

| Android | Call-log sync (v1.2.1) | Caller ID card | Outgoing number for card | Screening role | Recording |
|---|---|---|---|---|---|
| 7.x–9 (24–28) | unchanged | via PHONE_STATE (number visible with Phone permission; ≥9 needs Call Log) | `NEW_OUTGOING_CALL` (Outgoing-calls permission) | n/a | attach own-recorder file |
| 10–12 (29–32) | unchanged | PHONE_STATE if number visible; **reliable with screening role** | call-redirection role (existing) | `ROLE_CALL_SCREENING` via system dialog | attach own-recorder file |
| 13–14 (33–34) | unchanged | as above + notification permission required | as above | as above | attach own-recorder file |

Capability diagnostics (on the main screen) are derived from the real state: permissions, held roles, notification permission and the CRM's answer — never hard-coded. Where a feature is unavailable the app keeps syncing calls as before.

## Device checklist still to run (needs hardware)
1. Update over v1.2.1: pairing, checkpoint and retry queue intact; new name/icon.
2. Android 7/8/9: outgoing card appears when dialing; no crash without notification channels.
3. Android 10+: grant screening role → incoming card for an assigned lead; unknown number → "Unknown caller"; call never delayed/blocked.
4. Android 13+: card appears only after notification permission.
5. OEMs (Xiaomi/Oppo/Vivo/Realme/Samsung): heads-up display, auto-start, battery restrictions.
6. Consent dialog → upload of a real recording → encrypted storage → playback in the CRM → AI summary on the timeline.
7. Call from CRM `Call` button on Android Chrome opens the dialer; the call syncs and links to the follow-up purpose shown.
