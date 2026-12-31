# Stage 9 — Blocked / Not Verified

| Item | Why | What you should do |
|---|---|---|
| Production / Render behaviour | Not deployed or connected, as instructed | Test forgot-password on staging after deploy |
| Your real data | Production database not touched | Back up before `migrate` (Stage 4 added tables) |
| n8n, Google Sheets, WhatsApp, Razorpay, SMTP | No credentials; only mocks / invalid hosts | One real test message and payment in test mode |
| Android Caller app | Not part of this code base | Pair a phone and make a test call |
| Passkeys / biometrics on hardware | No devices; virtual authenticator only (Stage 4) | Try Windows Hello and your phone |
| iOS Safari, Firefox, on-screen keyboard | Not available | Manual check |
| Screen reader accessibility | Not available | Manual check |
| Load and race conditions under concurrency | Not run | Re-run the earlier Locust tests on staging |
| Invoice Generator | Not in this code base | Share it if it exists elsewhere |
| Git history containing `db.sqlite3` | Needs your approval; history was not rewritten | Make the repository private, change those passwords |
