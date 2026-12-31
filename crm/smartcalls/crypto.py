"""Application-level encryption for recordings: bytes are encrypted BEFORE they are handed to any storage backend."""
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings


class RecordingCryptoError(Exception):
    pass


def _keys():
    raw = getattr(settings, "RECORDING_ENCRYPTION_KEYS", "") or ""
    return [k.strip() for k in raw.split(",") if k.strip()]


def keys_configured():
    try:
        _fernet()
        return True
    except RecordingCryptoError:
        return False


def _fernet():
    keys = _keys()
    if not keys:
        raise RecordingCryptoError("no recording encryption key configured")
    try:
        return MultiFernet([Fernet(k.encode()) for k in keys])
    except (ValueError, TypeError) as exc:
        raise RecordingCryptoError("invalid recording encryption key") from exc


def encrypt(data: bytes) -> bytes:
    return _fernet().encrypt(data)


def decrypt(token: bytes) -> bytes:
    try:
        return _fernet().decrypt(token)
    except InvalidToken as exc:
        raise RecordingCryptoError("recording cannot be decrypted with the configured keys") from exc
