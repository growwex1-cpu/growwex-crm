"""
Settings used ONLY for running the automated tests:

    python manage.py test --settings=kota_money.settings_test

* Production settings (kota_money/settings.py) are untouched. They force HTTPS (SECURE_SSL_REDIRECT) and secure
  cookies, which make Django's plain-HTTP test client receive 301 redirects instead of pages.
* The database is ALWAYS a throw-away SQLite file in the system temp directory. DATABASE_URL is deliberately ignored,
  so a test run can never connect to (or create/alter a `test_*` database on) a production PostgreSQL server even if
  the shell still has the production DATABASE_URL exported.
* No real secrets: SECRET_KEY is a fixed test value; outbound integrations are not configured.
* The n8n webhooks point at a reserved ``.invalid`` host (RFC 2606: it can never resolve). Without this the tests
  inherit the PRODUCTION webhook URL from settings.py, and every test that saves a lead through the Add/Edit Lead
  form would try to POST a fake lead to the real n8n workflow (Google Sheet row, Gmail, WhatsApp) when the test
  machine is online. Tests that need to observe a send mock ``requests.post`` and still work (the URL is non-empty).
"""
import tempfile
from pathlib import Path

from .settings import *  # noqa: F401,F403

_TMP = Path(tempfile.gettempdir())

SECRET_KEY = "test-only-secret-key-not-for-production"
SECURE_SSL_REDIRECT = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]

N8N_LEAD_WEBHOOK_URL = "https://n8n.invalid/webhook/kota-money-lead-test"
N8N_LEAD_UPDATE_WEBHOOK_URL = ""
N8N_API_KEY = ""

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": str(_TMP / "kota_money_test_main.sqlite3"),
        # A FILE (not :memory:) so the multi-threaded Lead-ID test can share it; generous busy timeout for lock waits.
        # GWX_TEST_DB_SUFFIX lets several test processes run in parallel without sharing one file.
        "TEST": {"NAME": str(_TMP / f"kota_money_test_run{__import__('os').environ.get('GWX_TEST_DB_SUFFIX', '')}.sqlite3")},
        "OPTIONS": {"timeout": 30},
    }
}


# --- reliability manager: tests must be deterministic and independent of each other -------------------------------
# Every automatic behaviour is OFF by default in tests; the tests that exercise it switch it on with override_settings.
OPS_AUTO_ANALYZE = False
OPS_AUTO_MITIGATION = False
OPS_KILL_SWITCH = False
OPS_ADMISSION_CONTROL = False             # no extra shared-state queries per request (existing query-count tests); admission tests enable it
OPS_CIRCUIT_BREAKER_ENABLED = False      # existing lead-sync tests simulate repeated failures; breaker tests enable it
OPS_RETRY_BUDGET_ENABLED = False
OPS_RETRY_JITTER = 0.0                   # exact retry delays, as the existing tests assert
OPS_SHARED_CACHE_SECONDS = 0             # always read shared state from the (rolled-back) test database: no leakage

# --- upgrade ---
N8N_AUTH_EMAIL_WEBHOOK_URL = "https://n8n.invalid/webhook/growwex-auth-email-test"
N8N_WEBHOOK_KEY = "test-key"
N8N_WEBHOOK_SECRET = "test-signing-secret"
PUBLIC_BASE_URL = "https://crm.test"
AUTH_EMAIL_ASYNC = False
# Existing suites create the same lead repeatedly; the duplicate-confirmation step has its own tests that switch it on.
CRM_DUPLICATE_LEAD_GUARD = False


# The pre-existing Add Lead / Convert Contact tests were written for the inline (wait-for-n8n) path. Production now
# defaults to queueing off-request; tests_queue_reliability.py covers that default explicitly with override_settings.
CRM_LEAD_SYNC_INLINE_CREATE = True

# The legacy suites create superusers freely; tests_exclusive_super_admin.py switches the guard on with override_settings.
EXCLUSIVE_SUPER_ADMIN = False


# --- multi-tenancy tests --------------------------------------------------------------------------------------------
# The legacy suites run inside the Growwex organisation context (tenancy/testrunner.py). TENANCY_MODE comes from the
# environment (off|shadow|enforce) so the SAME suite can be executed in every mode: `TENANCY_MODE=enforce python manage.py test`.
TEST_RUNNER = "tenancy.testrunner.TenantAwareRunner"
TENANCY_TEST_DEFAULT_ORG = True

# Test-only speed-up: the default PBKDF2 hasher costs ~0.2 s per create_user() on a small CI box. Production settings are untouched.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

# Existing owner-console tests sign in with force_login and no second factor; the MFA suites switch this on per test.
PLATFORM_OWNER_MFA_REQUIRED = False
ORG_ADMIN_MFA_REQUIRED = False
