"""
Token + webhook-signature helpers - PURE (no Django imports; unit-testable anywhere).

Password-reset / e-mail-verification tokens
  * The raw token is `secrets.token_urlsafe(32)` (256 bits of entropy). It is shown ONLY in the link that is e-mailed.
  * The database stores `hash_token(raw)` = HMAC-SHA256(server secret, raw). A leaked database therefore cannot be
    turned back into working links, and lookups are by the hash (no timing oracle on the raw value).
  * Tokens are single-use and expire (see models.AuthToken).

Django -> n8n webhook signing
  * Every call carries `X-Growwex-Timestamp` (unix seconds) and `X-Growwex-Signature: sha256=<hex>` where the HMAC is
    over "<timestamp>.<message>". For the auth e-mails the message is auth_tokens.canonical_string(): event, request id,
    recipient and link, newline-joined. n8n recomputes it and rejects anything stale (> 5 min) or tampered, so a leaked
    webhook key alone cannot make the mailbox send a link of the attacker's choosing.
"""
import hashlib
import hmac
import secrets
import time

TOKEN_BYTES = 32
SIGNATURE_TOLERANCE_SECONDS = 300


def new_token():
    return secrets.token_urlsafe(TOKEN_BYTES)


def hash_token(raw, secret):
    key = secret if isinstance(secret, bytes) else str(secret).encode("utf-8")
    return hmac.new(key, str(raw).encode("utf-8"), hashlib.sha256).hexdigest()


def tokens_match(a_hex, b_hex):
    return hmac.compare_digest(str(a_hex).encode("utf-8"), str(b_hex).encode("utf-8"))


def sign_body(secret, timestamp, body):
    """Returns the header value 'sha256=<hex>' for a body (bytes or str)."""
    key = secret if isinstance(secret, bytes) else str(secret).encode("utf-8")
    raw = body if isinstance(body, bytes) else str(body).encode("utf-8")
    mac = hmac.new(key, f"{int(timestamp)}.".encode("utf-8") + raw, hashlib.sha256).hexdigest()
    return "sha256=" + mac


def verify_signature(secret, timestamp, body, signature, now=None, tolerance=SIGNATURE_TOLERANCE_SECONDS):
    """True only for a fresh, correctly signed body. Never raises."""
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    now = time.time() if now is None else now
    if abs(now - ts) > tolerance:
        return False
    return hmac.compare_digest(sign_body(secret, ts, body).encode("utf-8"), str(signature or "").encode("utf-8"))


def mask_email(email):
    """'rahul.sharma@gmail.com' -> 'r*********a@gmail.com' (used in admin screens / logs)."""
    local, _, domain = str(email or "").partition("@")
    if not domain:
        return "***"
    if len(local) <= 2:
        return local[:1] + "*" + "@" + domain
    return local[0] + "*" * (len(local) - 2) + local[-1] + "@" + domain
