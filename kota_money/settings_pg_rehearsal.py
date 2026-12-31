"""
Settings for rehearsing migrations / tests on a SYNTHETIC PostgreSQL database. Never for production, never for a real customer copy.

    set GWX_SYNTHETIC_PG=host=<local socket dir or localhost>;port=5432;user=postgres;password=;name=gwx_synthetic_xxx
    python manage.py migrate --settings=kota_money.settings_pg_rehearsal

Safety interlocks (the process refuses to start if any fails):
  * the database NAME must start with "gwx_synthetic";
  * the HOST must be local: "localhost", 127.0.0.1, ::1, or a unix-socket directory;
  * DATABASE_URL is ignored entirely (a production URL exported in the shell can never be picked up here).
Everything else is inherited from settings_test (fast hasher, inert integrations, no secure-cookie redirects).
"""
import os

from .settings_test import *  # noqa: F401,F403

_raw = os.environ.get("GWX_SYNTHETIC_PG", "")
_cfg = dict(part.split("=", 1) for part in _raw.split(";") if "=" in part)
if not _cfg.get("name", "").startswith("gwx_synthetic"):
    raise RuntimeError("settings_pg_rehearsal: set GWX_SYNTHETIC_PG with name=gwx_synthetic... (refusing to guess a database).")
_host = _cfg.get("host", "localhost")
if not (_host in ("localhost", "127.0.0.1", "::1") or _host.startswith("/")):
    raise RuntimeError(f"settings_pg_rehearsal: host {_host!r} is not local; refusing to connect.")

DATABASES = {"default": {
    "ENGINE": "django.db.backends.postgresql", "NAME": _cfg["name"], "USER": _cfg.get("user", "postgres"),
    "PASSWORD": _cfg.get("password", ""), "HOST": _host, "PORT": _cfg.get("port", ""),
    "TEST": {"NAME": "test_" + _cfg["name"]},
}}
