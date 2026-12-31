"""
Central n8n webhook service (Settings > Integrations > n8n Automation).

Every automation asks THIS module "where do I send, and may I?" instead of reading its own setting:

    resolved = webhooks.resolve(webhooks.PASSWORD_RESET)
    resolved.problem()          # '' or a clear, safe-to-show reason (disabled / not configured)

and reports the outcome with ``record_result()`` so the Integrations screen can show Connection Status, Last
Successful Execution and Last Error. New workflows that have no dedicated CRM code yet call ``send()``.

Resolution order for a workflow URL (never the other way round, so nothing already deployed stops working):
  1. the URL saved in Settings (WebhookConfig.url)
  2. Lead Sync only: the legacy admin value (Setting "n8n_webhook_url") written by the previous release
  3. the deployment environment variable (BUILTIN_WORKFLOWS[...]["env"]), e.g. N8N_LEAD_WEBHOOK_URL
Disabled means disabled: ``resolve().enabled`` is False and no request may be made.

The HTTP layer is ``http_post()``: one place that calls ``requests.post``. Existing timeout, retry, circuit-breaker and
queue behaviour stays where it was (n8n_integration.post_payload, lead_sync, auth_tokens) and now goes through it.
"""
import logging
import socket
import time
from dataclasses import dataclass
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import resilience, webhook_urls
from .models import WebhookConfig

logger = logging.getLogger("crm.n8n")

# ------------------------------------------------------------------ workflow keys
LEAD_SYNC = "lead_sync"
PASSWORD_RESET = "password_reset_email"
STAFF_WELCOME = "staff_welcome_email"
FOLLOWUP_REMINDERS = "followup_reminders"
WHATSAPP_AUTOMATION = "whatsapp_automation"
CONTACT_SYNC = "contact_sync"
BULK_WHATSAPP = "bulk_whatsapp_campaigns"

# Auth e-mail events -> the workflow that delivers them. password_reset / password_changed must NEVER use Lead Sync.
AUTH_EVENT_WORKFLOW = {
    "password_reset": PASSWORD_RESET,
    "password_changed": PASSWORD_RESET,
    "verify_email": STAFF_WELCOME,
}
AUTH_WORKFLOWS = frozenset(AUTH_EVENT_WORKFLOW.values())

# Environment fallbacks for deployments that configured these workflows before this screen existed.
# Staff Welcome falls back to the same auth e-mail workflow that already delivered verification e-mails.
BUILTIN_WORKFLOWS = {
    LEAD_SYNC: {"env": "N8N_LEAD_WEBHOOK_URL", "legacy_url_setting": "n8n_webhook_url", "legacy_enabled_setting": "n8n_enabled"},
    PASSWORD_RESET: {"env": "N8N_AUTH_EMAIL_WEBHOOK_URL"},
    # The verification e-mail is delivered by the SAME n8n workflow as password reset. With no URL of its own, the Staff Welcome card
    # therefore uses the Password Reset Email card's URL (then the environment variable), so configuring one is enough.
    STAFF_WELCOME: {"env": "N8N_AUTH_EMAIL_WEBHOOK_URL", "shared_with": PASSWORD_RESET},
    FOLLOWUP_REMINDERS: {},
    WHATSAPP_AUTOMATION: {},
    CONTACT_SYNC: {},
    BULK_WHATSAPP: {},
}

TEST_EVENT = "webhook_test"
# (connect, read): fail fast when n8n cannot be reached, same budget as the lead sync (n8n_integration.REQUEST_TIMEOUT).
DEFAULT_TIMEOUT = (3.05, 15)
TEST_TIMEOUT = (3.05, 10)


# ------------------------------------------------------------------ errors (messages are safe to show to an admin)
class WebhookError(Exception):
    """Base class. str(exc) never contains a webhook URL or credential."""


class WebhookNotConfigured(WebhookError):
    pass


class WebhookDisabled(WebhookError):
    pass


class WebhookDeliveryError(WebhookError):
    def __init__(self, message, http_status=None):
        super().__init__(message)
        self.http_status = http_status


# ------------------------------------------------------------------ resolution
@dataclass(frozen=True)
class Resolved:
    key: str
    name: str
    url: str
    enabled: bool
    source: str        # "database" | "legacy" | "environment" | "none"

    @property
    def configured(self):
        return bool(self.url)

    @property
    def usable(self):
        return self.enabled and self.configured

    def problem(self):
        """'' when a request may be made, else a clear reason (no URL in it)."""
        if not self.enabled:
            return f"The {self.name} workflow is disabled in Settings \u2192 Integrations."
        if not self.configured:
            return (f"The {self.name} webhook is not configured. "
                    "Add its URL in Settings \u2192 Integrations \u2192 n8n Automation.")
        return ""


def allow_http():
    """Plain http:// webhooks are accepted only while DEBUG is on (local development)."""
    return bool(settings.DEBUG)


def resolve_row(row, key=None):
    """Resolution for an already-loaded WebhookConfig row (or None when the key has no row)."""
    from .settings_store import get_bool, get_setting

    key = key or row.key
    spec = BUILTIN_WORKFLOWS.get(key, {})
    enabled = row.is_enabled if row is not None else True
    legacy_enabled = spec.get("legacy_enabled_setting")
    if legacy_enabled and not get_bool(legacy_enabled):
        enabled = False                      # the previous release's on/off switch still turns Lead Sync off

    url, source = "", "none"
    if row is not None and row.url.strip():
        url, source = row.url.strip(), "database"
    else:
        legacy = (get_setting(spec["legacy_url_setting"]).strip() if spec.get("legacy_url_setting") else "")
        shared = resolve(spec["shared_with"]) if spec.get("shared_with") else None
        if legacy:
            url, source = legacy, "legacy"
        elif shared is not None and shared.url:
            url, source = shared.url, "shared"
        elif spec.get("env"):
            env = str(getattr(settings, spec["env"], "") or "").strip()
            if env:
                url, source = env, "environment"
    return Resolved(key=key, name=(row.name if row is not None else key), url=url, enabled=enabled, source=source)


def resolve(key):
    return resolve_row(WebhookConfig.objects.filter(key=key).first(), key)


def require_usable(key):
    """Returns the Resolved workflow, or raises WebhookDisabled / WebhookNotConfigured with a clear message."""
    resolved = resolve(key)
    if not resolved.enabled:
        raise WebhookDisabled(resolved.problem())
    if not resolved.configured:
        raise WebhookNotConfigured(resolved.problem())
    return resolved


# ------------------------------------------------------------------ transport (the ONLY requests.post in the webhook layer)
def http_post(url, *, json=None, data=None, headers=None, timeout=DEFAULT_TIMEOUT, allow_redirects=None):
    """One HTTP POST. Raises requests exceptions like requests.post; does NOT call raise_for_status()."""
    kwargs = {"headers": headers or {"Content-Type": "application/json"}, "timeout": timeout}
    if json is not None:
        kwargs["json"] = json
    if data is not None:
        kwargs["data"] = data
    if allow_redirects is not None:
        kwargs["allow_redirects"] = allow_redirects
    return requests.post(url, **kwargs)


# ------------------------------------------------------------------ status recording
def describe_exception(exc, url=""):
    """A short, credential-free description of a request failure (no URL, no path token, no response body)."""
    if isinstance(exc, requests.exceptions.Timeout):
        text = "The request timed out."
    elif isinstance(exc, requests.exceptions.SSLError):
        text = "The secure (SSL/TLS) connection could not be verified."
    elif isinstance(exc, requests.exceptions.ConnectionError):
        text = "Could not connect to the webhook host."
    else:
        response = getattr(exc, "response", None)
        if response is not None and getattr(response, "status_code", None):
            text = f"The webhook answered HTTP {response.status_code}."
        else:
            text = f"Request failed ({type(exc).__name__})."
    return webhook_urls.redact_text(text, url)


def record_result(key, ok, *, http_status=None, error="", url=""):
    """
    Remembers the outcome on the workflow row (Connection Status / Last Successful Execution / Last Error). Never raises
    and never lets a bookkeeping problem disturb the caller: it runs in its own savepoint.
    """
    now = timezone.now()
    fields = {"last_checked_at": now, "last_http_status": http_status,
              "last_status": WebhookConfig.STATUS_SUCCESS if ok else WebhookConfig.STATUS_FAILED}
    if ok:
        fields["last_success_at"] = now
    else:
        fields["last_error"] = webhook_urls.redact_text(error, url)[:500]
        fields["last_error_at"] = now
    try:
        with transaction.atomic():
            WebhookConfig.objects.filter(key=key).update(**fields)
    except Exception:  # noqa: BLE001 - status bookkeeping must never break an automation
        logger.exception("Could not record webhook status for %s", key)


# ------------------------------------------------------------------ test connection
@dataclass(frozen=True)
class TestResult:
    __test__ = False        # not a pytest/unittest class

    ok: bool
    message: str
    http_status: int = None
    elapsed_ms: int = None


def build_test_payload(key):
    """The dedicated test event. It carries no customer data; a workflow must answer it and take NO real action."""
    return {
        "event": TEST_EVENT,
        "test": True,
        "dry_run": True,
        "workflow_key": key,
        "source": "growwex-crm",
        "sent_at": timezone.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "message": "Connection test from Growwex CRM. Reply 200 and take no action (no e-mail, no WhatsApp, no sheet row).",
    }


def _resolves_to_private_network(host):
    """True only when DNS positively answers with a private/loopback/link-local address (DNS-rebinding / SSRF guard).
    A name that does not resolve is left to the request itself, which fails with a clear connection error."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    return any(webhook_urls.is_private_address(info[4][0]) for info in infos)


def test_connection(key):
    """
    Sends the safe test event to one workflow and reports what happened. Never raises.
    * a disabled or unconfigured workflow is refused (no request is made),
    * redirects are not followed, the circuit breaker is not touched (a test must not open or close it),
    * the result never contains the URL, the payload or any credential.
    """
    resolved = resolve(key)
    if not resolved.enabled:
        return TestResult(False, "This workflow is disabled. Enable it first, then test the connection.")
    if not resolved.configured:
        return TestResult(False, "No webhook URL is configured for this workflow yet.")
    url = resolved.url
    error = webhook_urls.validate_url(url, allow_http=allow_http() or resolved.source in ("environment", "legacy"))
    if error:
        record_result(key, False, error=error, url=url)
        return TestResult(False, error)
    host = urlparse(url).hostname or ""
    if _resolves_to_private_network(host):
        message = "The webhook host resolves to a private network address, which is not allowed."
        record_result(key, False, error=message, url=url)
        return TestResult(False, message)

    payload = build_test_payload(key)
    started = time.perf_counter()
    try:
        if key in AUTH_WORKFLOWS:
            from . import auth_tokens
            body, headers = auth_tokens.build_signed_request(TEST_EVENT, payload)
            response = http_post(url, data=body, headers={**headers, "X-Growwex-Test": "1"}, timeout=TEST_TIMEOUT, allow_redirects=False)
        else:
            headers = {"Content-Type": "application/json", "X-Growwex-Test": "1", "X-Growwex-Event": TEST_EVENT}
            response = http_post(url, json=payload, headers=headers, timeout=TEST_TIMEOUT, allow_redirects=False)
    except requests.exceptions.RequestException as exc:
        message = describe_exception(exc, url)
        record_result(key, False, error=message, url=url)
        return TestResult(False, message, elapsed_ms=int((time.perf_counter() - started) * 1000))
    except Exception as exc:  # noqa: BLE001 - a test button must always answer
        message = f"Unexpected error ({type(exc).__name__})."
        record_result(key, False, error=message, url=url)
        return TestResult(False, message)

    elapsed = int((time.perf_counter() - started) * 1000)
    status = response.status_code
    if 200 <= status < 300:
        record_result(key, True, http_status=status)
        return TestResult(True, f"Connected \u2014 the workflow answered HTTP {status}.", status, elapsed)
    if 300 <= status < 400:
        message = f"The webhook answered HTTP {status} (a redirect). Use the final production URL."
    elif status in (401, 403):
        message = f"HTTP {status}: the workflow rejected the request (check its authentication settings)."
    elif status == 404:
        message = "HTTP 404: the webhook was not found. Check the URL and that the workflow is active (production URL, not test URL)."
    elif status == 400:
        message = ("HTTP 400: the workflow rejected the test event. It is reachable, but the workflow should "
                   f"answer the \u201c{TEST_EVENT}\u201d event with 200 and take no action.")
    elif status >= 500:
        message = (f"HTTP {status}: the workflow reported an error. If it has no \u201c{TEST_EVENT}\u201d guard yet it may "
                   "reject the test payload (nothing was sent to any customer; see docs/N8N_INTEGRATIONS.md).")
    else:
        message = f"HTTP {status}: the workflow rejected the request."
    record_result(key, False, http_status=status, error=message, url=url)
    return TestResult(False, message, status, elapsed)


# ------------------------------------------------------------------ generic send (workflows without dedicated CRM code yet)
def breaker_name(key):
    """Lead Sync keeps the original shared 'n8n' breaker (unchanged behaviour); every other workflow gets its own, so one
    failing workflow can never pause lead delivery."""
    return "n8n" if key == LEAD_SYNC else f"n8n:{key}"


def send(key, event, payload=None, *, timeout=DEFAULT_TIMEOUT):
    """
    POSTs {"event": event, "workflow_key": key, **payload} to the workflow and returns the HTTP status.

    Raises WebhookDisabled / WebhookNotConfigured (clear message, no request made) or WebhookDeliveryError (network
    error, open circuit breaker or non-2xx answer; the message is credential-free). The outcome is recorded either way.
    """
    if event == TEST_EVENT:
        raise ValueError("Use test_connection() for the test event.")
    resolved = require_usable(key)
    error = webhook_urls.validate_url(resolved.url, allow_http=allow_http() or resolved.source in ("environment", "legacy"))
    if error:
        record_result(key, False, error=error, url=resolved.url)
        raise WebhookNotConfigured(f"The {resolved.name} webhook URL is not valid: {error}")
    breaker = breaker_name(key)
    decision = resilience.before_call(breaker)
    if not decision.allowed:
        raise WebhookDeliveryError(f"{resolved.name} is temporarily paused after repeated failures; retry in {decision.retry_after:.0f}s.")
    body = {"event": event, "workflow_key": key, **(payload or {})}
    started = time.perf_counter()
    try:
        response = http_post(resolved.url, json=body, timeout=timeout)
        resilience.record_latency(breaker, time.perf_counter() - started)
        response.raise_for_status()
    except requests.exceptions.RequestException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        resilience.record_failure(breaker, status=status, exc=exc)
        message = describe_exception(exc, resolved.url)
        logger.warning("n8n workflow %s failed (%s): %s", key, webhook_urls.mask_url(resolved.url), message)
        record_result(key, False, http_status=status, error=message, url=resolved.url)
        raise WebhookDeliveryError(message, status) from None
    resilience.record_success(breaker)
    record_result(key, True, http_status=response.status_code)
    return response.status_code
