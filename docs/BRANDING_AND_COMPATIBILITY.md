# Kota Money → Growwex rebranding: what changed, what deliberately did not

## Changed (customer- and staff-facing)
* Android: app name/launcher label (`Growwex Caller`), new Growwex icon (vector + adaptive), pairing screen text, notifications and channel names ("Growwex Activity Warning", "Growwex activity monitoring"), setup/OEM instructions, the Android README and guides.
* CRM: the inactivity-warning notification text sent to phones, export file names (`growwex-leads-…`, `growwex-contacts-…`), JS header comment, staff-facing docs. Templates/pages already used the Growwex `BRAND` context (verified by `crm.tests_branding`).

## Deliberately NOT changed (compatibility)
| Item | Why |
|---|---|
| Android `applicationId` and `namespace` `com.kotamoney.caller`, Kotlin package | Changing the id makes Android treat the update as a *different app*: the old app stays installed, the pairing token (Keystore-encrypted prefs), call-log checkpoint and retry queue are lost. Kept so v1.3.0 installs **over** v1.2.x. |
| Pref/database file names `kota_caller_secure_prefs`, `kota_activity_prefs`, `kota_activity.db`, `kota_sync.db`, notification **channel ids** `kota_*`, WorkManager unique-work names | They hold existing pairing/queue data; channel ids carry users' notification settings. Only *display names* changed. |
| Django project package `kota_money`, `DJANGO_SETTINGS_MODULE`, Render service names, DB, migrations | Internal; renaming breaks deployment and migration history. |
| Historical lead IDs / `KM-` prefixes and customer data | Existing records must keep their identity. |
| n8n workflow files and their node/workflow names (`n8n_workflows/*`) | Live automations; preserved per the migration brief. Edit them inside n8n if the old name must disappear from internal e-mails. |
| Historical reports in `docs/` (merge/upgrade/root-cause reports) | They describe past work and quote real file names. |

Guards: `crm/tests_branding.py` (CRM) and `verification/check_compat_and_branding.py` (Android) fail if a customer-facing mention returns or a compatibility identifier changes.
