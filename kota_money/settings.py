"""
Django settings for the Growwex CRM project (internal package name: kota_money).
"""

import os
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# -----------------------------------------------------------------
# SECURITY
# -----------------------------------------------------------------
# Replace this with a fresh secret before deploying:
#   python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")

DEBUG = os.environ.get("DEBUG", "0").lower() in ("1", "true", "yes", "on")

SECURE_SSL_REDIRECT = os.environ.get("SECURE_SSL_REDIRECT", "1") != "0"
# Opt-in HSTS (0 = off). Start small (3600) once HTTPS is confirmed on the real domain; browsers cache it.
SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", "0") or 0)
SESSION_COOKIE_SECURE = os.environ.get("SESSION_COOKIE_SECURE", "1") != "0"      # only set 0 for plain-HTTP local work
CSRF_COOKIE_SECURE = os.environ.get("CSRF_COOKIE_SECURE", "1") != "0"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Lax"
SECURE_HSTS_INCLUDE_SUBDOMAINS = os.environ.get("SECURE_HSTS_INCLUDE_SUBDOMAINS", "0") == "1"
SECURE_HSTS_PRELOAD = os.environ.get("SECURE_HSTS_PRELOAD", "0") == "1"
SECURE_REFERRER_POLICY = "same-origin"
CSP_MODE = os.environ.get("CSP_MODE", "report-only").strip().lower()      # report-only | enforce | off
CSP_EXTRA = os.environ.get("CSP_EXTRA", "")
CALL_DEVICE_TOKEN_DAYS = int(os.environ.get("CALL_DEVICE_TOKEN_DAYS", "180") or 0)   # 0 = tokens never expire
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

def _csv(name, default):
    return [v.strip() for v in os.environ.get(name, default).split(",") if v.strip()]


# Environment driven; the defaults are the current Render host, so an existing deployment behaves as before.
ALLOWED_HOSTS = _csv("ALLOWED_HOSTS", "kota-money-crm.onrender.com")
if os.environ.get("RENDER_EXTERNAL_HOSTNAME"):                      # set by Render itself
    ALLOWED_HOSTS.append(os.environ["RENDER_EXTERNAL_HOSTNAME"])
CSRF_TRUSTED_ORIGINS = _csv("CSRF_TRUSTED_ORIGINS", "https://kota-money-crm.onrender.com")
if DEBUG:
    ALLOWED_HOSTS += ["localhost", "127.0.0.1"]

# -----------------------------------------------------------------
# APPS
# -----------------------------------------------------------------
INSTALLED_APPS = [
    "tenancy.admin_config.PlatformAdminConfig",  # Django admin, restricted to PlatformOwner (tenancy/admin_site.py)
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "tenancy",
    "crm",
    "engage",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "tenancy.headers.ContentSecurityPolicyMiddleware",
    # Private by default: noindex header on everything that is not a registered public page (engage/seo.py).
    "engage.seo.NoIndexMiddleware",
    'whitenoise.middleware.WhiteNoiseMiddleware',
    # Reliability manager (crm/ops): request timing, X-Request-ID, SQL-shape sampling and admission control for HEAVY
    # read-only routes. After WhiteNoise so static files are not measured; before Session/Auth so the timing covers
    # everything else. Pure pass-through when OPS_ENABLED=0 and fail-safe: it can never break a request.
    # Request id on every request + log line, DB outage -> 503 page, lead-sync self-heal kick (crm/request_context.py).
    "crm.request_context.RequestContextMiddleware",
    "crm.ops.middleware.OpsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Organisation context from the signed-in user's membership (tenancy/middleware.py). Must precede the attendance gate.
    "tenancy.middleware.TenantContextMiddleware",
    # Platform Owner MFA gate, idle/absolute session limits (tenancy/owner_security.py). Needs request.is_platform_owner from above.
    "tenancy.owner_security.OwnerSecurityMiddleware",
    # Must stay AFTER Authentication + Messages: locks non-admin staff out of
    # every CRM page unless they have an ACTIVE attendance record today.
    "crm.middleware.AttendanceRequiredMiddleware",
]

ROOT_URLCONF = "kota_money.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "tenancy.context_processors.tenancy_nav",
                "tenancy.context_processors.tenancy_nav",
                # Makes N8N_FORM_URL (and other settings below) available
                # inside every template without passing it manually.
                "kota_money.context_processors.site_settings",
                # Drives the sidebar Start Day / Working / Day Ended control.
                "crm.context_processors.attendance_widget",
            ],
        },
    },
]

WSGI_APPLICATION = "kota_money.wsgi.application"

# -----------------------------------------------------------------
# DATABASE
# -----------------------------------------------------------------
# Uses DATABASE_URL when set (Render/Postgres in production); falls back to
# local SQLite for local development. Works the same way on both backends —
# no SQLite-only queries are used anywhere in the app.
import dj_database_url  # noqa: E402

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
        conn_health_checks=True,
    )
}

# -----------------------------------------------------------------
# CACHE
# -----------------------------------------------------------------
# Per-process in-memory cache (no Redis / paid service needed). Used ONLY for short-lived, non-sensitive
# data - filter dropdown lists and two admin analytics aggregates (see crm/cache_utils.py). Each gunicorn
# worker keeps its own copy, so every entry has a short TTL. Switched to a no-op cache while the test suite
# runs so cached values can never leak between tests.
if "test" in sys.argv:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}
elif os.environ.get("REDIS_URL"):
    # Optional shared cache (pip package `redis` is in requirements.txt). With it, cache_utils.bump() invalidates ALL
    # gunicorn workers at once instead of only the one that handled the write. Short socket timeouts + cache_utils'
    # fail-safe wrappers mean a Redis outage costs a recompute, never an error page. The key prefix keeps several
    # deployments that share one Redis server from ever reading each other's entries.
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": os.environ["REDIS_URL"],
            "KEY_PREFIX": os.environ.get("CACHE_KEY_PREFIX", "growwex"),
            "TIMEOUT": 300,
            "OPTIONS": {"socket_connect_timeout": 2, "socket_timeout": 2},
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "kota-crm-default",
            "OPTIONS": {"MAX_ENTRIES": 500},
        }
    }

# -----------------------------------------------------------------
# PASSWORD VALIDATION
# -----------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# -----------------------------------------------------------------
# INTERNATIONALIZATION
# -----------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

# -----------------------------------------------------------------
# STATIC FILES
# -----------------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# -----------------------------------------------------------------
# LOGGING
# -----------------------------------------------------------------
# Render captures stdout as the app's log stream, so a plain StreamHandler
# on the console is all that's needed to see these in the Render dashboard.
# Previously there was NO LOGGING config at all: any logger.info(...) call
# anywhere in the app (e.g. crm/calling_api.py's [CALLING API] diagnostic
# logs) would silently go nowhere, since Python's logging module only
# auto-configures a WARNING-level "handler of last resort" with no
# handlers attached to a custom logger. Root-caused this while adding the
# calling-sync diagnostic logging — the logs would have been invisible in
# production even after being added.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "request_id": {"()": "crm.request_context.RequestIdFilter"},
    },
    "formatters": {
        "with_request_id": {"format": "%(asctime)s %(levelname)s %(name)s rid=%(request_id)s %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "filters": ["request_id"], "formatter": "with_request_id"},
    },
    "loggers": {
        "crm": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}

# -----------------------------------------------------------------
# AUTH
# -----------------------------------------------------------------
# Login stays with ModelBackend; RolePermissionBackend answers user.has_perm("crm.<permission>") from the staff
# member's role (crm/rbac.py). Superusers (Super Admin) pass every check in Django itself.
AUTHENTICATION_BACKENDS = [
    "tenancy.throttle.ThrottledModelBackend",       # ModelBackend + brute-force / credential-stuffing lockouts (tenancy/throttle.py)
    "crm.backends.RolePermissionBackend",
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

# SMTP from the environment. Without EMAIL_HOST, mail is only printed to the log and the app says "not sent".
EMAIL_HOST = os.environ.get("EMAIL_HOST", "").strip()
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587") or 587)
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", "0") == "1"                        # port 465
EMAIL_USE_TLS = not EMAIL_USE_SSL and os.environ.get("EMAIL_USE_TLS", "1") != "0"   # port 587
EMAIL_TIMEOUT = 10                                                                  # never hang a web worker
EMAIL_BACKEND = ("django.core.mail.backends.smtp.EmailBackend" if EMAIL_HOST
                 else "django.core.mail.backends.console.EmailBackend")
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL", "Growwex CRM <no-reply@growwex.local>")

# -----------------------------------------------------------------
# KOTA MONEY CRM SETTINGS
# -----------------------------------------------------------------
# Reference only — this is the ORIGINAL n8n Lead Form the native Django
# LeadForm (crm/forms.py) is built to mirror field-for-field (order, types,
# required rules, labels). The CRM does NOT redirect users here and does
# NOT submit to this URL; it exists purely so anyone auditing the form can
# cross-check it against the source. Updated to the current form referenced
# in the latest integration request (previously pointed at an older form id).
N8N_FORM_URL = os.environ.get("N8N_FORM_URL", "")

# Shared secret n8n's HTTP Request node sends back as the X-N8N-API-KEY
# header when it posts a submitted lead to /api/leads/create/. Set this
# via an environment variable — never hardcode the real value here.
#   export N8N_API_KEY="some-long-random-secret"
# With no env var set (e.g. fresh local checkout), the API key check
# always fails closed — the endpoint simply rejects every request
# rather than silently accepting unauthenticated ones.
N8N_API_KEY = os.environ.get("N8N_API_KEY", "")
# 1 (default) = the legacy shared key above is still accepted for the Growwex organisation. Set 0 ONLY after every workflow uses an
# organisation key (docs/migration/N8N_API_KEY_MIGRATION.md) and the owner has approved retiring it.
N8N_LEGACY_KEY_ENABLED = os.environ.get("N8N_LEGACY_KEY_ENABLED", "1")

# Outbound: Django CRM -> n8n Production webhook. The native "Add New
# Lead" Django form (crm/views.py:lead_create) POSTs every newly created
# lead here so the existing n8n Gmail / Google Sheets / WhatsApp
# automation keeps running. Never hardcode this elsewhere in the code —
# always read it from this setting.
#   export N8N_LEAD_WEBHOOK_URL="https://example.app.n8n.cloud/webhook/00000000-0000-0000-0000-000000000000"
# Falls back to the known production URL if the env var isn't set, so a
# fresh checkout still works out of the box — override it per-environment
# via the env var instead of editing this file.
# No default: a production address must never live in the code. Set it here or in Settings -> Integrations.
N8N_LEAD_WEBHOOK_URL = os.environ.get("N8N_LEAD_WEBHOOK_URL", "")
# Sent as X-Growwex-Key, only to the two URLs above from the environment (never to a tenant-entered address).
N8N_LEAD_WEBHOOK_KEY = os.environ.get("N8N_LEAD_WEBHOOK_KEY", "")

# -----------------------------------------------------------------
# UPGRADE: multi-tab Google Sheets, secure password reset / e-mail verification (via n8n), automations
# -----------------------------------------------------------------
# Tab used for leads that have no requirement category (every lead created before the upgrade, or an unmatched
# free-text requirement). Rename the old "Sheet1" tab to this name (google_sheets_row_colour/Code.gs setupTabs()).
CRM_DEFAULT_SHEET_TAB = os.environ.get("CRM_DEFAULT_SHEET_TAB", "Loans")
# Create Lead: ask for confirmation when the same phone + same requirement was already entered recently.
CRM_DUPLICATE_LEAD_GUARD = os.environ.get("CRM_DUPLICATE_LEAD_GUARD", "1") != "0"
CRM_DUPLICATE_LEAD_WINDOW_HOURS = float(os.environ.get("CRM_DUPLICATE_LEAD_WINDOW_HOURS", "72"))

# Public https URL of this CRM, used to build the links in password-reset / verification e-mails. Set it in
# production (e.g. https://crm.example.com) so a forged Host header can never end up inside an e-mailed link.
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
# Django -> n8n "send e-mail" workflow (workflows/growwex_auth_email.json). The key is checked by the n8n Webhook
# node (Header Auth); the secret signs every body (HMAC-SHA256) so n8n can also verify integrity + freshness.
N8N_AUTH_EMAIL_WEBHOOK_URL = os.environ.get("N8N_AUTH_EMAIL_WEBHOOK_URL", "")
N8N_WEBHOOK_KEY = os.environ.get("N8N_WEBHOOK_KEY", "")
N8N_WEBHOOK_SECRET = os.environ.get("N8N_WEBHOOK_SECRET", "")
PASSWORD_RESET_TOKEN_MINUTES = int(os.environ.get("PASSWORD_RESET_TOKEN_MINUTES", "30"))
EMAIL_VERIFY_TOKEN_HOURS = int(os.environ.get("EMAIL_VERIFY_TOKEN_HOURS", "48"))
# Reset links are only e-mailed to a VERIFIED address (nobody is auto-verified: see manage.py verify_staff_emails).
PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL = os.environ.get("PASSWORD_RESET_REQUIRES_VERIFIED_EMAIL", "1") != "0"
PASSWORD_RESET_MAX_PER_EMAIL_PER_HOUR = int(os.environ.get("PASSWORD_RESET_MAX_PER_EMAIL_PER_HOUR", "3"))
PASSWORD_RESET_MAX_PER_IP_PER_HOUR = int(os.environ.get("PASSWORD_RESET_MAX_PER_IP_PER_HOUR", "10"))
# Send the e-mail from a background thread so the response time never reveals whether an account exists.
AUTH_EMAIL_ASYNC = "test" not in sys.argv
AUTH_EMAIL_TIMEOUT = float(os.environ.get("AUTH_EMAIL_TIMEOUT", "8"))

# -----------------------------------------------------------------
# IMPORTS / BACKGROUND WORK
# -----------------------------------------------------------------
# Where uploaded CSV/Excel import files are kept while being processed. This is
# NOT publicly served. (These are admin data-import sheets — the CRM never stores
# customer document files.)
IMPORT_UPLOAD_DIR = Path(os.environ.get("IMPORT_UPLOAD_DIR", BASE_DIR / "import_uploads"))

# Run bulk jobs / imports inline instead of in a worker thread (used by tests).
CRM_JOBS_INLINE = False

# Lead -> n8n -> Google Sheets sync queue (crm/lead_sync.py).
# Automatic background delivery after a Lead is saved. Switched OFF while running the test
# suite so no test can ever POST to the real n8n webhook.
CRM_LEAD_SYNC_AUTODISPATCH = "test" not in sys.argv
# Minimum seconds between two sends inside one drain (Google Sheets write quota is ~60/min).
# Lead-sync queue safety nets (see docs/QUEUE_AND_BUSY_FIX.md)
CRM_LEAD_SYNC_PASS_SECONDS = float(os.environ.get("CRM_LEAD_SYNC_PASS_SECONDS", "50"))   # one drain pass never runs longer
CRM_LEAD_SYNC_KICK_SECONDS = float(os.environ.get("CRM_LEAD_SYNC_KICK_SECONDS", "30"))   # web fallback re-check interval
# "1" = the Add Lead / Convert Contact request waits for n8n (the old behaviour). Default: the lead is saved, the sync is
# queued and delivered off-request, so a slow n8n can never hold a web worker.
CRM_LEAD_SYNC_INLINE_CREATE = os.environ.get("CRM_LEAD_SYNC_INLINE_CREATE", "0").strip().lower() in ("1", "true", "yes", "on")
CRM_LEAD_SYNC_MIN_INTERVAL = float(os.environ.get("CRM_LEAD_SYNC_MIN_INTERVAL", "1.0"))
# OPTIONAL second n8n webhook used ONLY for edits/updates (not for a brand-new lead). Point it at
# a small workflow that just does the Google Sheets "Append or Update Row" so edits never re-trigger
# the new-lead Gmail / WhatsApp nodes. Empty = edits use N8N_LEAD_WEBHOOK_URL as well.
N8N_LEAD_UPDATE_WEBHOOK_URL = os.environ.get("N8N_LEAD_UPDATE_WEBHOOK_URL", "")

# Uploaded files above this size are streamed to a temp file by Django.
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

# -----------------------------------------------------------------
# STAFF ATTENDANCE (Start Day / End Day)
# -----------------------------------------------------------------
# Business timezone for work_date and the 10:00-19:00 window. Explicit (not
# just TIME_ZONE) so attendance can never silently shift if TIME_ZONE changes.
ATTENDANCE_TIMEZONE = os.environ.get("ATTENDANCE_TIMEZONE", "Asia/Kolkata")
ATTENDANCE_WORK_START = os.environ.get("ATTENDANCE_WORK_START", "10:00")  # HH:MM, business tz
ATTENDANCE_WORK_END = os.environ.get("ATTENDANCE_WORK_END", "19:00")      # auto-end moment
# Worked duration (actual, start -> end) decides the status of a day that WAS started:
#   >= full-day minimum            -> PRESENT
#   >= half-day minimum            -> HALF DAY
#   below the half-day minimum     -> ABSENT (too little work to count even as a half day)
# Full-day minimum = expected full day - tolerance. Expected 8h (480) with a 90 min tolerance gives
# 6h30: a normal ~7h day (late start / early finish) is PRESENT, while 5-6h is HALF DAY.
# (The old rule was a flat 480 minutes, so ~7h wrongly came out as Half Day.)
# ATTENDANCE_FULL_DAY_MIN_MINUTES can still be set directly to override the computed value.
ATTENDANCE_EXPECTED_FULL_DAY_MINUTES = int(os.environ.get("ATTENDANCE_EXPECTED_FULL_DAY_MINUTES", "480"))
ATTENDANCE_FULL_DAY_TOLERANCE_MINUTES = int(os.environ.get("ATTENDANCE_FULL_DAY_TOLERANCE_MINUTES", "90"))
ATTENDANCE_FULL_DAY_MIN_MINUTES = int(os.environ.get(
    "ATTENDANCE_FULL_DAY_MIN_MINUTES",
    ATTENDANCE_EXPECTED_FULL_DAY_MINUTES - ATTENDANCE_FULL_DAY_TOLERANCE_MINUTES))
ATTENDANCE_HALF_DAY_MIN_MINUTES = int(os.environ.get("ATTENDANCE_HALF_DAY_MIN_MINUTES", "240"))
# Weekly off day (Python weekday(): Monday=0 ... Sunday=6).
ATTENDANCE_WEEKLY_OFF_WEEKDAY = 6
# Master switch. Leave True in production; set ATTENDANCE_ENFORCED=0 only as an
# emergency off-switch (staff are then never locked out; nothing else changes).
ATTENDANCE_ENFORCED = os.environ.get("ATTENDANCE_ENFORCED", "1").lower() in ("1", "true", "yes", "on")

# How many reverse proxies sit in front of Django and append to X-Forwarded-For
# (Render's load balancer = 1; add 1 if you also put Cloudflare in front).
# 0 = ignore X-Forwarded-For entirely and use the socket address. The client IP
# is taken from that many hops from the RIGHT, so a staff member can't spoof it
# by sending their own X-Forwarded-For header. Verify on the Attendance
# Verification settings page: it shows the IP the server currently sees for you.
ATTENDANCE_TRUSTED_PROXY_COUNT = int(os.environ.get("ATTENDANCE_TRUSTED_PROXY_COUNT", "1"))

# -----------------------------------------------------------------
# OPERATIONS: autonomous reliability manager (docs/AUTONOMOUS_OPS.md)
# -----------------------------------------------------------------
# SAFE ROLLOUT DEFAULTS: measurement and the Operations dashboard are ON (cheap, read-only). Anything that CHANGES
# behaviour is OFF until an operator opts in with an environment variable:
#   OPS_AUTO_ANALYZE=1      periodic background diagnostics (one instance per interval)
#   OPS_AUTO_MITIGATION=1   allow-listed, self-expiring, audited mitigations (needs OPS_AUTO_ANALYZE or run_diagnostics)
# OPS_KILL_SWITCH=1 disables every autonomous behaviour at deploy level (an admin cannot clear it from the app).
def _env_flag(name, default=False):
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name, default):
    value = os.environ.get(name, "").strip()
    return int(value) if value.isascii() and value.isdigit() else default


OPS_ENABLED = _env_flag("OPS_ENABLED", True)                       # cheap per-request timing + X-Request-ID
OPS_AUTO_ANALYZE = _env_flag("OPS_AUTO_ANALYZE", False)            # OFF by default (opt-in)
OPS_AUTO_MITIGATION = _env_flag("OPS_AUTO_MITIGATION", False)      # OFF by default (opt-in)
OPS_AI_ENABLED = _env_flag("OPS_AI_ENABLED", False)                # opt-in: advisory AI (also needs OPS_AI_MODEL + OPS_AI_API_KEY env)
OPS_SLOW_REQUEST_MS = _env_int("OPS_SLOW_REQUEST_MS", 2000)
OPS_ADMISSION_CONTROL = _env_flag("OPS_ADMISSION_CONTROL", True)   # only ever acts while the audited defer mitigation is active
OPS_KILL_SWITCH = _env_flag("OPS_KILL_SWITCH", False)              # 1 = disable ALL autonomous behaviour (deployment-level)
OPS_CIRCUIT_BREAKER_ENABLED = _env_flag("OPS_CIRCUIT_BREAKER_ENABLED", True)
OPS_RETRY_BUDGET_ENABLED = _env_flag("OPS_RETRY_BUDGET_ENABLED", True)
OPS_RETRY_BUDGET_PER_MINUTE = _env_int("OPS_RETRY_BUDGET_PER_MINUTE", 30)
OPS_CB_FAILURE_THRESHOLD = _env_int("OPS_CB_FAILURE_THRESHOLD", 5)
OPS_DEFERRED_EXPORTS = _env_flag("OPS_DEFERRED_EXPORTS", True)
OPS_DEFERRED_MAX_QUEUE = _env_int("OPS_DEFERRED_MAX_QUEUE", 20)
OPS_RECOVERY_STEPS = _env_int("OPS_RECOVERY_STEPS", 4)
OPS_RECOVERY_STEP_SECONDS = _env_int("OPS_RECOVERY_STEP_SECONDS", 60)
OPS_SHARED_CACHE_SECONDS = _env_int("OPS_SHARED_CACHE_SECONDS", 5)
OPS_CONFIRMATIONS = _env_int("OPS_CONFIRMATIONS", 2)               # consecutive runs that must agree before an automatic action
OPS_SHED_SECONDS = _env_int("OPS_SHED_SECONDS", 300)               # how long "defer heavy requests" lasts (self-expiring)
OPS_QUERY_SAMPLE_RATE = float(os.environ.get("OPS_QUERY_SAMPLE_RATE", "0.1") or "0.1")   # share of requests whose SQL shapes are sampled
OPS_MAX_CONCURRENT_EXPORTS = _env_int("OPS_MAX_CONCURRENT_EXPORTS", 3)   # 0 = unlimited

# Background jobs: "thread" (default, previous behaviour) or "worker" (jobs stay queued for `manage.py run_jobs`).
CRM_JOBS_MODE = os.environ.get("CRM_JOBS_MODE", "thread").strip().lower()
CRM_JOB_REAP_MINUTES = _env_int("CRM_JOB_REAP_MINUTES", 60)

# -----------------------------------------------------------------
# STAFF CRM ACTIVITY MONITORING (mobile heartbeat + 15-minute inactivity rule)
# -----------------------------------------------------------------
# Everything is measured from what the CRM web page itself reports; the server clock is the only clock.
# The CRM cannot (and does not claim to) know which OTHER phone app a staff member is using.
ACTIVITY_MONITORING_ENABLED = os.environ.get("ACTIVITY_MONITORING_ENABLED", "1").lower() in ("1", "true", "yes", "on")
ACTIVITY_HEARTBEAT_SECONDS = int(os.environ.get("ACTIVITY_HEARTBEAT_SECONDS", "60"))      # page -> server ping
ACTIVITY_REPORT_MIN_SECONDS = int(os.environ.get("ACTIVITY_REPORT_MIN_SECONDS", "30"))    # max 1 activity ping / 30 s
ACTIVITY_SERVER_MIN_SECONDS = int(os.environ.get("ACTIVITY_SERVER_MIN_SECONDS", "5"))     # server ignores faster repeats
ACTIVITY_INACTIVITY_MINUTES = int(os.environ.get("ACTIVITY_INACTIVITY_MINUTES", "15"))    # business rule
ACTIVITY_WARNING_MINUTES = int(os.environ.get("ACTIVITY_WARNING_MINUTES", "12"))          # warning shown from here
ACTIVITY_ACTIVE_WINDOW_SECONDS = int(os.environ.get("ACTIVITY_ACTIVE_WINDOW_SECONDS", "120"))  # "CRM Active" if this recent
ACTIVITY_CREDIT_SECONDS = int(os.environ.get("ACTIVITY_CREDIT_SECONDS", "60"))            # active time credited per interaction
ACTIVITY_NETWORK_GRACE_SECONDS = int(os.environ.get("ACTIVITY_NETWORK_GRACE_SECONDS", "150"))   # missed heartbeats tolerated
ACTIVITY_DISCONNECT_SECONDS = int(os.environ.get("ACTIVITY_DISCONNECT_SECONDS", "300"))   # silent this long -> Session Disconnected
ACTIVITY_LUNCH_MAX_MINUTES = int(os.environ.get("ACTIVITY_LUNCH_MAX_MINUTES", "50"))      # a lunch counts as valid this long (business rule: 50 min)
# Live assigned-customer-call channel (Android -> /api/staff-activity/live-call/). Separate from calling sync.
ACTIVITY_LIVE_CALL_TTL_SECONDS = int(os.environ.get("ACTIVITY_LIVE_CALL_TTL_SECONDS", "180"))          # no update for this long -> call is stale, stops counting
ACTIVITY_LIVE_CALL_HEARTBEAT_SECONDS = int(os.environ.get("ACTIVITY_LIVE_CALL_HEARTBEAT_SECONDS", "60"))  # Android refresh interval while on a call (keep well below TTL)
ACTIVITY_DEVICE_POLL_SECONDS = int(os.environ.get("ACTIVITY_DEVICE_POLL_SECONDS", "60"))              # Android warning-status poll interval

# Exactly one Super Admin (the existing owner). Nobody else can be granted it, and the owner cannot be demoted/deleted through the app.
EXCLUSIVE_SUPER_ADMIN = os.environ.get("EXCLUSIVE_SUPER_ADMIN", "1").strip().lower() in ("1", "true", "yes", "on")

# --- Multi-tenancy (Phase 2) ---------------------------------------------------------------------------------------
# off | shadow | enforce  (see tenancy/managers.py and docs/tenancy/TENANT_MIGRATION_PLAN.md section 2.3).
# Default is "enforce" now that the audits and the full suite pass in enforce mode. Instant rollback without a deploy of code:
# set the environment variable TENANCY_MODE=off (or shadow to only log unscoped queries).
TENANCY_MODE = os.environ.get("TENANCY_MODE", "enforce").strip().lower()
if TENANCY_MODE not in ("off", "shadow", "enforce"):
    TENANCY_MODE = "enforce"      # an unknown value must never silently disable isolation
# Uploaded org logos only (imports are never served from here). Served through an organisation-checked view.
MEDIA_ROOT = os.environ.get("MEDIA_ROOT", str(BASE_DIR / "media"))

# Legacy single-company WhatsApp routing (engage/views_whatsapp.py): events that cannot be matched to a phone number go to the ONLY
# configured WhatsApp organisation. Ends automatically when a second organisation configures WhatsApp; set to 0 to disable it now.
ENGAGE_LEGACY_SINGLE_ORG_ROUTING = os.environ.get("ENGAGE_LEGACY_SINGLE_ORG_ROUTING", "1").strip() not in ("0", "false", "no", "off")


# -----------------------------------------------------------------
# PLATFORM OWNER SECURITY, SIGN-IN THROTTLING  (docs/security/*.md)
# -----------------------------------------------------------------
def _flag(name, default):
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


PLATFORM_OWNER_MFA_REQUIRED = _flag("PLATFORM_OWNER_MFA_REQUIRED", "1")          # environment-only on purpose (cannot be weakened in-app)
PLATFORM_OWNER_IDLE_TIMEOUT_MINUTES = os.environ.get("PLATFORM_OWNER_IDLE_TIMEOUT_MINUTES", "30")
PLATFORM_OWNER_SESSION_MAX_HOURS = os.environ.get("PLATFORM_OWNER_SESSION_MAX_HOURS", "8")
PLATFORM_OWNER_REAUTH_MINUTES = os.environ.get("PLATFORM_OWNER_REAUTH_MINUTES", "10")
MFA_ENCRYPTION_KEYS = os.environ.get("MFA_ENCRYPTION_KEYS", "")                    # comma-separated Fernet keys, newest first
ORG_ADMIN_MFA_REQUIRED = _flag("ORG_ADMIN_MFA_REQUIRED", "1")
STAFF_MFA_REQUIRED = _flag("STAFF_MFA_REQUIRED", "0")
# Passkeys (WebAuthn). Unset in production = passkeys off. RP ID is a bare domain; origins are full https:// origins.
WEBAUTHN_RP_ID = os.environ.get("WEBAUTHN_RP_ID", "")
WEBAUTHN_ALLOWED_ORIGINS = os.environ.get("WEBAUTHN_ALLOWED_ORIGINS", "")
WEBAUTHN_RP_NAME = os.environ.get("WEBAUTHN_RP_NAME", "Growwex CRM")
AUTH_THROTTLE_ENABLED = _flag("AUTH_THROTTLE_ENABLED", "1")
# Number of reverse proxies in front of Django that you trust to append to X-Forwarded-For (Render: 1). 0 = ignore the header.
AUTH_THROTTLE_TRUSTED_PROXIES = int(os.environ.get("AUTH_THROTTLE_TRUSTED_PROXIES", "0") or 0)


# -----------------------------------------------------------------
# FILE STORAGE (docs/operations/PERSISTENT_STORAGE_GUIDE.md)
# -----------------------------------------------------------------
FILE_STORAGE_BACKEND = os.environ.get("FILE_STORAGE_BACKEND", "local")          # local (default, unchanged) | s3
S3_BUCKET = os.environ.get("S3_BUCKET", "")
S3_REGION = os.environ.get("S3_REGION", "")
S3_ENDPOINT_URL = os.environ.get("S3_ENDPOINT_URL", "")
S3_ACCESS_KEY_ID = os.environ.get("S3_ACCESS_KEY_ID", "")
S3_SECRET_ACCESS_KEY = os.environ.get("S3_SECRET_ACCESS_KEY", "")
S3_PREFIX = os.environ.get("S3_PREFIX", "")
S3_ADDRESSING_STYLE = os.environ.get("S3_ADDRESSING_STYLE", "")
S3_SERVER_SIDE_ENCRYPTION = os.environ.get("S3_SERVER_SIDE_ENCRYPTION", "")

# -----------------------------------------------------------------
# PHASE 3 - SMART CALLING (AI call summaries, recording, caller ID)
# Everything here is read from the SERVER environment only. Nothing is ever sent to the Android app or the browser.
# See docs/AI_PROVIDER_CONFIGURATION.md and docs/RECORDING_CONSENT_AND_PRIVACY.md.
# -----------------------------------------------------------------
# Summaries: AI_PROVIDER = anthropic | openai_compatible | none (default none = feature inert, nothing is sent anywhere)
CALL_AI_PROVIDER = os.environ.get("CALL_AI_PROVIDER", "none").strip().lower()
CALL_AI_API_KEY = os.environ.get("CALL_AI_API_KEY", "")
CALL_AI_BASE_URL = os.environ.get("CALL_AI_BASE_URL", "").rstrip("/")      # blank = the provider's public endpoint
CALL_AI_MODEL = os.environ.get("CALL_AI_MODEL", "")                        # blank = provider default in crm/smartcalls/ai.py
# Speech-to-text (OpenAI-compatible /audio/transcriptions: OpenAI, Groq, a self-hosted Whisper server ...)
CALL_STT_API_KEY = os.environ.get("CALL_STT_API_KEY", "")
CALL_STT_BASE_URL = os.environ.get("CALL_STT_BASE_URL", "https://api.openai.com/v1").rstrip("/")
CALL_STT_MODEL = os.environ.get("CALL_STT_MODEL", "whisper-1")
CALL_AI_TIMEOUT = float(os.environ.get("CALL_AI_TIMEOUT", "60"))
CALL_AI_MAX_ATTEMPTS = int(os.environ.get("CALL_AI_MAX_ATTEMPTS", "5"))
# Recordings are encrypted by the application BEFORE they reach storage. Comma-separated Fernet keys (first = current, the rest
# only decrypt, which allows rotation). Generate one:  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
RECORDING_ENCRYPTION_KEYS = os.environ.get("RECORDING_ENCRYPTION_KEYS", "")
RECORDING_MAX_BYTES = int(os.environ.get("RECORDING_MAX_BYTES", str(25 * 1024 * 1024)))
# Per-device request limits for the smart-calling APIs: {scope: (max requests, window seconds)}
SMARTCALL_RATE_LIMITS = {}
