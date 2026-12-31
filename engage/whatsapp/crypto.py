"""
Authenticated encryption at rest for Meta credentials (Fernet: AES-128-CBC + HMAC-SHA256).

The key is NEVER stored in the database or the repository. It comes from the environment variable
ENGAGE_ENCRYPTION_KEY (one key, or several comma-separated for rotation: the FIRST encrypts, all decrypt).
There is deliberately no fallback key derived from SECRET_KEY: without the variable, secrets cannot be saved.

Generate a key:  python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""
import os

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

ENV_KEY = "ENGAGE_ENCRYPTION_KEY"


class SecretsNotConfigured(Exception):
    """ENGAGE_ENCRYPTION_KEY is missing or not a valid Fernet key."""


class SecretDecryptError(Exception):
    """Stored secret cannot be decrypted (wrong/rotated-away key or corrupted value)."""


def _fernet(keys=None):
    raw = os.environ.get(ENV_KEY, "") if keys is None else keys
    parts = [k.strip() for k in raw.split(",") if k.strip()]
    if not parts:
        raise SecretsNotConfigured(f"{ENV_KEY} is not set.")
    try:
        return MultiFernet([Fernet(k.encode()) for k in parts])
    except (ValueError, TypeError):
        raise SecretsNotConfigured(f"{ENV_KEY} is not a valid Fernet key.") from None


def is_configured(keys=None):
    try:
        _fernet(keys)
        return True
    except SecretsNotConfigured:
        return False


def generate_key():
    return Fernet.generate_key().decode()


def encrypt(plaintext, keys=None):
    if not isinstance(plaintext, str) or plaintext == "":
        raise ValueError("Nothing to encrypt.")
    return _fernet(keys).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(token, keys=None):
    try:
        return _fernet(keys).decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        raise SecretDecryptError("Stored secret could not be decrypted with the configured key.") from None


def last4(secret):
    return secret[-4:] if secret and len(secret) >= 8 else ""


def mask(hint):
    """What the UI may show for a stored secret. Never the value, only a fixed mask plus the last 4 characters."""
    return ("\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022" + hint) if hint else ""
