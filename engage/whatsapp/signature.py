"""Meta webhook authenticity: X-Hub-Signature-256 over the RAW body, and the GET verification handshake."""
import hashlib
import hmac


def verify_signature(app_secret, raw_body, header):
    """True only if header == 'sha256=' + HMAC-SHA256(app_secret, raw_body). Constant-time. Fails closed."""
    if not app_secret or not header or not isinstance(raw_body, (bytes, bytearray)):
        return False
    prefix = "sha256="
    if not header.startswith(prefix):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), bytes(raw_body), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode("ascii"), header[len(prefix):].strip().lower().encode("utf-8", "ignore"))


def verify_challenge(params, expected_token):
    """Returns the hub.challenge to echo, or None if the handshake is not valid."""
    if not expected_token or params.get("hub.mode") != "subscribe":
        return None
    given = params.get("hub.verify_token") or ""
    challenge = params.get("hub.challenge") or ""
    if not challenge or not hmac.compare_digest(given.encode("utf-8"), expected_token.encode("utf-8")):
        return None
    return challenge
