"""
Webhook fan-out: durable, signature-preserving forwarding of Meta's ORIGINAL request to another receiver (n8n).

Rules (see docs/WHATSAPP_WEBHOOK_FANOUT.md):
* The receiver gets the byte-identical raw body and the original X-Hub-Signature-256 (and legacy X-Hub-Signature) header.
  The body is sent as bytes (`data=`), never parsed and re-serialised, so the signature stays valid.
* Loop protection: every forwarded request carries X-Growwex-Forwarded: 1; a request arriving WITH that header is never
  forwarded again, and a target URL that points back at this application is refused.
* Outcomes: DELIVERED (2xx) | RETRY (could not connect, or any non-2xx answer) | UNCONFIRMED (request was sent but the
  receiver did not answer in time: it may have processed it, so it is NOT resent automatically, which would risk a
  duplicate in n8n; an administrator can resend it from the settings page).
"""
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

import requests

log = logging.getLogger("engage.whatsapp")

LOOP_HEADER = "X-Growwex-Forwarded"
GATEWAY_HEADER = "X-Growwex-Gateway-Token"      # shared secret proving the request came from the Growwex gateway (never logged)
MIN_TOKEN_LEN = 32
EVENT_HEADER = "X-Growwex-Event-Id"
CONNECT_TIMEOUT, READ_TIMEOUT = 5, 15
MAX_ATTEMPTS = 12
# seconds to wait AFTER failed attempt N (1-based): 30s, 2m, 10m, 30m, 1h, 3h, 6h, 12h, 24h, 24h, 24h  (about 4 days total)
BACKOFF = (30, 120, 600, 1800, 3600, 10800, 21600, 43200, 86400, 86400, 86400)

DELIVERED, RETRY, UNCONFIRMED = "delivered", "retry", "unconfirmed"


@dataclass(frozen=True)
class Result:
    outcome: str
    http_status: int = None
    error: str = ""


def retry_delay(attempts_done):
    """Seconds until the next attempt after `attempts_done` failed attempts, or None when attempts are exhausted."""
    if attempts_done >= MAX_ATTEMPTS:
        return None
    return BACKOFF[min(attempts_done, len(BACKOFF)) - 1]


def validate_target_url(url, own_hosts=(), own_path="", allow_http=False):
    """Returns '' if usable, else a reason. Refuses anything that could send events back to ourselves."""
    try:
        p = urlsplit((url or "").strip())
    except ValueError:
        return "The forward URL is not a valid URL."
    if p.scheme not in (("https", "http") if allow_http else ("https",)) or not p.hostname:
        return "The forward URL must be an https URL."
    if p.username or p.password:
        return "The forward URL must not contain a username or password."
    if p.hostname.lower() in {h.lower() for h in own_hosts} and (not own_path or p.path.rstrip("/") == own_path.rstrip("/")):
        return "The forward URL points at this application's own webhook; that would create a loop."
    return ""


def token_problem(token):
    """'' if usable, NOT_CONFIGURED if empty, else a reason. Never includes the token itself."""
    if not token:
        return NOT_CONFIGURED
    if len(token) < MIN_TOKEN_LEN or any(c.isspace() for c in token) or not token.isascii():
        return f"The gateway token must be at least {MIN_TOKEN_LEN} plain characters with no spaces."
    return ""


def forward_headers(original, event_id, gateway_token=""):
    """Headers to send: the ORIGINAL signature headers and content type, plus our markers. `original` is a plain dict
    with the keys signature_256, signature_sha1, content_type, user_agent (any may be empty)."""
    h = {"Content-Type": original.get("content_type") or "application/json", LOOP_HEADER: "1", EVENT_HEADER: event_id}
    if gateway_token:
        h[GATEWAY_HEADER] = gateway_token
    if original.get("signature_256"):
        h["X-Hub-Signature-256"] = original["signature_256"]
    if original.get("signature_sha1"):
        h["X-Hub-Signature"] = original["signature_sha1"]
    if original.get("user_agent"):
        h["User-Agent"] = original["user_agent"]
    return h


def deliver(url, body, headers, session=None):
    """One POST attempt of the exact bytes. Never raises."""
    session = session or requests
    try:
        resp = session.post(url, data=bytes(body), headers=headers, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
                            allow_redirects=False)
    except requests.exceptions.ConnectTimeout:
        return Result(RETRY, None, "Timed out connecting to the receiver.")
    except requests.exceptions.ReadTimeout:
        return Result(UNCONFIRMED, None, "The receiver did not answer in time; it may have processed the event.")
    except requests.exceptions.RequestException as e:
        return Result(RETRY, None, f"Could not connect to the receiver ({type(e).__name__}).")
    if 200 <= resp.status_code < 300:
        return Result(DELIVERED, resp.status_code)
    return Result(RETRY, resp.status_code, f"The receiver answered HTTP {resp.status_code}.")


# ----------------------------------------------------------------- queue / readiness decisions (pure)
OFF_VALUES = {"off", "0", "false", "no", "disabled"}
NOT_CONFIGURED = "not configured"


def forwarding_mode(env_value):
    """'off' ONLY when the operator explicitly says so (WHATSAPP_FORWARDING=off). A missing or invalid forward URL is NOT 'off':
    events are still queued, so nothing can be lost while the URL is being set up."""
    return "off" if (env_value or "").strip().lower() in OFF_VALUES else "on"


def should_queue(mode, looped):
    """Whether an authentic Meta request gets an outbox row. Deliberately takes NO information about the forward URL."""
    return mode == "on" and not looped


def forward_state(mode, problem):
    """off | active | waiting (URL not set yet) | misconfigured (URL rejected)."""
    if mode == "off":
        return "off"
    if problem == "":
        return "active"
    return "waiting" if problem == NOT_CONFIGURED else "misconfigured"


def cutover_blockers(app_secret_present, mode, problem, token_issue=""):
    """Reasons Meta's webhook verification (the production cutover click) must be refused right now."""
    out = []
    if not app_secret_present:
        out.append("The Meta App Secret is not saved in Growwex, so every event would be rejected.")
    if mode == "on":
        if problem == NOT_CONFIGURED:
            out.append("n8n forwarding is not configured: set WHATSAPP_N8N_FORWARD_URL to n8n's production webhook URL "
                       "(or set WHATSAPP_FORWARDING=off if Growwex should be the only receiver).")
        elif problem:
            out.append("The n8n forward URL is rejected: " + problem)
        if token_issue == NOT_CONFIGURED:
            out.append("The gateway authentication token is not set: set WHATSAPP_N8N_GATEWAY_TOKEN (32+ random characters) "
                       "and configure the same value in n8n, so that only Growwex can reach the workflow.")
        elif token_issue:
            out.append("The gateway authentication token is invalid: " + token_issue)
    return out


def verification_allowed(blockers, previously_verified):
    """First-time verification needs a clean bill of health. Re-verification of an already active webhook is allowed even if
    forwarding configuration is temporarily missing, because events are queued durably in the meantime."""
    return not blockers or bool(previously_verified)
