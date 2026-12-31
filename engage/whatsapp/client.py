"""
Meta Graph API client for the WhatsApp Business Cloud API (official API only).

* Authorization header is built per request and is never logged, stored or put in an exception message.
* Timeouts on every call. Retries: GET requests retry transient failures (timeouts, connection errors, 5xx, rate limits);
  POST /messages is NOT retried after a read timeout or a 5xx, because the message may already have been accepted and a
  retry could send a duplicate to a customer. It is retried only when Meta explicitly rejected it for rate limiting
  (nothing was sent) or when the connection could not even be opened.
* Every failure is raised as GraphError with a sanitised message.
"""
import logging
import re
import time

import requests

log = logging.getLogger("engage.whatsapp")

GRAPH_HOST = "https://graph.facebook.com"
DEFAULT_TIMEOUT = (5, 20)            # (connect, read) seconds
MAX_ATTEMPTS = 3
RETRY_AFTER_CAP = 5.0                # never sleep longer than this inside a web request
# Meta error codes that mean "slow down / throttled" (message NOT processed).
RATE_LIMIT_CODES = {4, 17, 32, 613, 80007, 130429, 131048, 131056}
TOKEN_LIKE = re.compile(r"EAA[A-Za-z0-9]{10,}")


def sanitize(text, secrets=()):
    """Remove credentials from any text before it is stored, logged or shown."""
    text = str(text or "")
    for s in secrets:
        if s and len(s) >= 6:
            text = text.replace(s, "[hidden]")
    text = TOKEN_LIKE.sub("[hidden]", text)
    return text[:400]


class GraphError(Exception):
    def __init__(self, message, *, status=None, code=None, subcode=None, fbtrace_id="", kind="http",
                 transient=False, rate_limited=False, outcome_unknown=False):
        super().__init__(message)
        self.message, self.status, self.code, self.subcode = message, status, code, subcode
        self.fbtrace_id, self.kind = fbtrace_id, kind
        self.transient, self.rate_limited, self.outcome_unknown = transient, rate_limited, outcome_unknown

    def __str__(self):
        return self.message

    @property
    def hint(self):
        """Plain-language next step for the most common failures (shown in the settings page)."""
        if self.rate_limited:
            return "Meta is rate limiting this number. Wait a few minutes and try again."
        if self.code == 190 or self.status == 401:
            return "The access token is invalid or expired. Generate a new permanent token and save it."
        if self.code in (10, 200, 299) or self.status == 403:
            return "The token lacks permission. It needs whatsapp_business_management and whatsapp_business_messaging."
        if self.code == 100 or self.status == 400 or self.status == 404:
            return "Meta rejected a value. Check the Phone Number ID, WABA ID and Graph API version."
        if self.kind in ("timeout", "connection"):
            return "Could not reach Meta. Check the server's internet access and try again."
        return ""


class GraphClient:
    def __init__(self, access_token, graph_version="v23.0", *, session=None, timeout=DEFAULT_TIMEOUT,
                 max_attempts=MAX_ATTEMPTS, sleep=time.sleep, host=GRAPH_HOST):
        if not access_token:
            raise ValueError("Access token is required.")
        self._token = access_token
        self.version = graph_version
        self.session = session or requests.Session()
        self.timeout, self.max_attempts, self._sleep, self.host = timeout, max_attempts, sleep, host

    # ------------------------------------------------------------------ core
    def _request(self, method, path, *, params=None, json=None, idempotent=True):
        url = f"{self.host}/{self.version}/{path.lstrip('/')}"
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        last = None
        for attempt in range(1, self.max_attempts + 1):
            delay = None
            try:
                resp = self.session.request(method, url, params=params, json=json, headers=headers,
                                            timeout=self.timeout, allow_redirects=False)
            except requests.exceptions.ConnectTimeout:
                last = GraphError("Timed out connecting to Meta.", kind="timeout", transient=True)
                retry = True                      # nothing was sent: safe for every method
            except requests.exceptions.Timeout:
                last = GraphError("Meta did not answer in time.", kind="timeout", transient=True,
                                  outcome_unknown=not idempotent)
                retry = idempotent
            except requests.exceptions.RequestException:
                last = GraphError("Could not connect to Meta.", kind="connection", transient=True,
                                  outcome_unknown=not idempotent)
                retry = idempotent
            else:
                err = self._error_from(resp)
                if err is None:
                    return self._json(resp)
                last = err
                retry = err.rate_limited or (idempotent and err.transient)
                delay = self._retry_after(resp)
            log.warning("whatsapp api %s %s attempt=%s/%s failed kind=%s status=%s code=%s",
                        method, self._safe_path(path), attempt, self.max_attempts, last.kind, last.status, last.code)
            if not retry or attempt == self.max_attempts:
                raise last
            self._sleep(min(delay if delay is not None else 0.5 * 2 ** (attempt - 1), RETRY_AFTER_CAP))
        raise last  # pragma: no cover

    @staticmethod
    def _safe_path(path):
        return re.sub(r"\d{6,}", "<id>", path)

    @staticmethod
    def _retry_after(resp):
        try:
            return float(resp.headers.get("Retry-After", ""))
        except (TypeError, ValueError):
            return None

    def _json(self, resp):
        try:
            data = resp.json()
        except ValueError:
            raise GraphError("Meta returned an unreadable response.", status=resp.status_code, kind="invalid_response") from None
        if not isinstance(data, dict):
            raise GraphError("Meta returned an unexpected response.", status=resp.status_code, kind="invalid_response")
        return data

    def _error_from(self, resp):
        if 200 <= resp.status_code < 300:
            return None
        body = {}
        try:
            body = resp.json().get("error", {}) or {}
        except (ValueError, AttributeError):
            pass
        code = body.get("code")
        rate = resp.status_code == 429 or code in RATE_LIMIT_CODES
        msg = sanitize(body.get("message") or f"Meta returned HTTP {resp.status_code}.", (self._token,))
        return GraphError(msg, status=resp.status_code, code=code, subcode=body.get("error_subcode"),
                          fbtrace_id=str(body.get("fbtrace_id") or "")[:60], kind="rate_limit" if rate else "http",
                          transient=rate or resp.status_code >= 500, rate_limited=rate,
                          outcome_unknown=False if rate else resp.status_code >= 500)

    # --------------------------------------------------------------- endpoints
    def get_phone_number(self, phone_number_id):
        return self._request("GET", f"{phone_number_id}",
                             params={"fields": "display_phone_number,verified_name,quality_rating"})

    def get_waba(self, waba_id):
        return self._request("GET", f"{waba_id}", params={"fields": "id,name"})

    def get_template(self, waba_id, name):
        """Templates with this name on the account (any language), with their approval status."""
        return self._request("GET", f"{waba_id}/message_templates",
                             params={"name": name, "fields": "name,status,language", "limit": 50})

    def send_template(self, phone_number_id, to, name, language, components=None):
        template = {"name": name, "language": {"code": language}}
        if components:
            template["components"] = components
        payload = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
                   "type": "template", "template": template}
        return self._request("POST", f"{phone_number_id}/messages", json=payload, idempotent=False)

    def send_text(self, phone_number_id, to, body):
        payload = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
                   "type": "text", "text": {"preview_url": False, "body": body}}
        return self._request("POST", f"{phone_number_id}/messages", json=payload, idempotent=False)


def message_id_from(response):
    """wamid from a /messages response, or None."""
    msgs = response.get("messages") if isinstance(response, dict) else None
    if isinstance(msgs, list) and msgs and isinstance(msgs[0], dict):
        return str(msgs[0].get("id") or "") or None
    return None
