# Growwex CRM - verification guide (Windows)

## 1. Automatic checks
From the project folder (the one containing `manage.py`):

    powershell -ExecutionPolicy Bypass -File scripts\verify_growwex.ps1
    (or double-click scripts\verify_growwex.bat)

It creates `.venv-verify`, installs `requirements.txt`, then runs, using `kota_money.settings_test` (temporary SQLite file;
production DATABASE_URL is ignored):
1. `python scripts\static_checks.py` (compile, url names, template tags, static/include targets - Django-free)
2. `manage.py check`
3. `manage.py makemigrations --check --dry-run`
4. `manage.py test` (full suite)
5. `manage.py collectstatic --dry-run`

Every check is PASS, FAIL or BLOCKED; the log is written to `verification_logs\verify-<time>.log`. Exit code 0 = no FAIL.
If pip fails (offline, psycopg2-binary), the Django checks are marked BLOCKED, not PASS - fix the install error and re-run.
Delete `.venv-verify` and `verification_logs` before zipping/committing.

## 2. Manual browser pass (not automated)
Create a throw-away admin and staff user in a LOCAL test database (never production), run
`python manage.py runserver --settings=kota_money.settings_test`, and check at 1440 / 1024 / 768 / 390 px:
login/logout, dashboard (cards, pipeline links, follow-up links, search box + Ctrl+K), lead create/edit/assign, contacts, calling,
attendance start/end (staff), holidays, import, staff list, reports, settings, password reset, 403 page.
Look for: horizontal scroll, clipped modal, broken sidebar drawer on phone, console errors, wrong logo/title.
Staff must NOT reach admin pages (expect 403).
