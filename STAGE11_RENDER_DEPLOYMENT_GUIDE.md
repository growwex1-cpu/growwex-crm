# Stage 11 — Render deployment guide (not executed; nothing was deployed)
- Runtime: Python 3.12.3 (Pillow 13 needs 3.11+). Build `bash build.sh`. Health check `/healthz/`.
- Start command: as in `render.yaml.example`. Database: Render PostgreSQL through `DATABASE_URL`, never SQLite.
- Static files: WhiteNoise (collected at build). Media: see blocker 3.

## Variables (set in the dashboard)
`DJANGO_SECRET_KEY` (keep the current one if the site already runs) · `DATABASE_URL` · `PYTHON_VERSION=3.12.3` ·
`PUBLIC_BASE_URL` · `ALLOWED_HOSTS` · `CSRF_TRUSTED_ORIGINS` · `MFA_ENCRYPTION_KEYS` · `WEBAUTHN_RP_ID` ·
`WEBAUTHN_ALLOWED_ORIGINS` · `AUTH_THROTTLE_TRUSTED_PROXIES=1` · `EMAIL_HOST` `EMAIL_PORT` `EMAIL_HOST_USER`
`EMAIL_HOST_PASSWORD` `DEFAULT_FROM_EMAIL` · `N8N_LEAD_WEBHOOK_URL` `N8N_LEAD_UPDATE_WEBHOOK_URL`
`N8N_LEAD_WEBHOOK_KEY` · `N8N_AUTH_EMAIL_WEBHOOK_URL` `N8N_WEBHOOK_KEY` `N8N_WEBHOOK_SECRET` ·
`FILE_STORAGE_BACKEND=s3` with `AWS_*`, or a disk and `MEDIA_ROOT` · optional `RAZORPAY_*`, `CSP_MODE`,
`SECURE_HSTS_SECONDS=3600`.

## Jobs
`render.yaml.example` lists cron services: auth e-mail retry, housekeeping, WhatsApp forwards. Run
`process_lead_sync` as a worker or cron as well. Cron and worker services are billed separately; check your plan.

## Order
Back up → set variables → deploy to a **staging** service with a copy of the database → `preflight` → run the journey
by hand → production in a quiet hour → watch logs and the Operations page.
