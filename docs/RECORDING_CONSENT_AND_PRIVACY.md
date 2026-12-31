# Call recording — consent, privacy and retention

> This document describes how the software behaves. It is **not legal advice**. Rules on recording calls differ by country/state and by who must consent;
> have counsel confirm your script and retention period before enabling recording for customers.

## Principles implemented
1. **Never secret.** The Android app captures no audio at all. A recording exists only if the staff member used their phone's own recorder and then deliberately attaches the file to a call.
2. **Staff consent, versioned.** Before the first upload the staff member reads the CRM's disclosure text and agrees. Consent is stored as append-only events (`RecordingConsent`) tied to the text version; a new text version requires fresh consent; withdrawing stops uploads immediately.
3. **Other party disclosure.** Each upload requires the explicit confirmation "the other person was told at the start of the call". The CRM refuses (`customer_not_informed`) otherwise and stores `customer_informed=true` only when given.
4. **Organisation switch.** Off by default (`Calling → Smart calling → Accept call recordings`). The server also refuses unless an encryption key is configured.
5. **No OEM/Android bypass.** No hidden microphone, no accessibility workaround, no overlay. Where a phone has no usable recorder the app states that recording is not supported.

## Storage and access
* Encrypted **before** storage with Fernet (AES-128-CBC + HMAC) using `RECORDING_ENCRYPTION_KEYS` (comma-separated, first key encrypts, others decrypt → rotation). Plus TLS in transit and your object store's own at-rest encryption when configured (private tenant storage, per-organisation key prefix). No public URL exists: audio is served only by `GET /calls/recordings/<id>/audio/` after authentication and authorisation, `Cache-Control: private, no-store`.
* Who can listen / download / read the transcript: the staff member who made the call, admins, and roles holding **View ALL staff call logs**. Colleagues who can see the lead see the summary only.
* Who can delete: the staff member who made the call, or an admin.
* **Audit trail** (`CallAudit`, no numbers/audio/text): upload, play, download, delete, retention purge, consent granted/withdrawn, transcript view, summary edit, denied attempts.

## Retention and deletion
* `Calling → Smart calling → Keep recordings for (days)` (default 90). `python manage.py purge_call_recordings` (daily cron) deletes the stored object and marks the row `deleted` (metadata and audit rows remain).
* Withdrawal of staff consent stops future uploads. Existing recordings follow retention; an admin or the call's staff member can delete one immediately from the call history.
* Back-ups of your database/object store follow your own back-up retention; account for that in your policy.

## What is sent to AI providers
Only when AI summaries are enabled: the recording's audio (to the speech-to-text provider) and the transcript (to the summary provider). Phone numbers are not sent. See `AI_PROVIDER_CONFIGURATION.md`.

## Suggested staff script (adapt with counsel)
"This call may be recorded to improve service and keep a record of your requirements. Is that okay?" — attach the recording only if the customer agreed.
