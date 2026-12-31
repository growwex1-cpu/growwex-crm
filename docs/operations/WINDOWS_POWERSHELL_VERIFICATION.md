# Reproduce the verification (Windows PowerShell, from the project root)

```powershell
# 0. Setup (once)
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
git checkout feature/phase2-final-verification
git log --oneline -1                      # compare with the commit in PHASE2_FINAL_VERIFICATION_REPORT.md

# 1. Checks and migration consistency (SQLite throw-away files; DATABASE_URL is ignored by the test settings)
$env:DJANGO_SETTINGS_MODULE = "kota_money.settings_test"
python manage.py check
python manage.py makemigrations --check --dry-run          # expect: No changes detected
python manage.py showmigrations tenancy                     # 0005_owner_mfa_and_auth_throttle, 0006_logo_private_storage

# 2. The complete Django suite (about 8-10 minutes on one core)
python manage.py test --noinput 2>&1 | Tee-Object suite.log
Select-String -Path suite.log -Pattern '^(FAIL|ERROR):|^Ran |^OK|^FAILED'

# 3. Just the new / affected suites
python manage.py test tenancy.tests_owner_security tenancy.tests_api_keys tenancy.tests_storage crm.tests_pagination_universal tenancy.tests_platform tenancy.tests_isolation --noinput

# 4. The 32 formerly failing tests (all should pass)
python manage.py test engage crm.tests_error_pages crm.tests_staff_credentials crm.tests_requirements_upgrade crm.tests_auth_email_regression crm.tests_performance crm.tests_exclusive_super_admin crm.tests_roles_permissions crm.tests_navigation crm.tests_hardening_ops crm.tests_reliability crm.tests_automation_api --noinput

# 5. SYNTHETIC PostgreSQL rehearsal (local server, NEVER production or a customer copy)
#    create an empty database whose name starts with gwx_synthetic
psql -U postgres -h localhost -c "CREATE DATABASE gwx_synthetic_rehearsal;"
Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue   # the rehearsal settings ignore it anyway
$env:GWX_SYNTHETIC_PG = "host=localhost;port=5432;user=postgres;password=<local-password>;name=gwx_synthetic_rehearsal"
$env:DJANGO_SETTINGS_MODULE = "kota_money.settings_pg_rehearsal"   # refuses non-local hosts and names not starting gwx_synthetic
python manage.py migrate --noinput
python manage.py makemigrations --check --dry-run
python manage.py migrate tenancy 0004        # reverse the two new migrations
python manage.py migrate tenancy             # and forward again
python manage.py test tenancy crm.tests_pagination_universal --noinput    # runs in a test_gwx_synthetic_rehearsal database
```
Notes: do not use `--keepdb` for the full suite on PostgreSQL (a reused test database kept state and produced false failures in my run). Never point `GWX_SYNTHETIC_PG` at Render or a restored customer backup; for that, follow `PHASE2_RELEASE_CHECKLIST.md` section 3 and keep `crm 0034`/`engage 0004` unapplied until approved.
