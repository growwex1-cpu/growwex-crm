"""Feature switches. Server environment decides what is POSSIBLE; organisation settings decide what is ENABLED."""
from django.conf import settings

from crm.settings_store import get_bool, get_int

DISCLOSURE_VERSION = "2026-12-v1"
DISCLOSURE_TEXT = (
    "Call recording is optional. Record a call only when the other person has been told, at the start of the call, that it may "
    "be recorded and has not objected. Recordings are encrypted, are visible only to you and authorised administrators, and "
    "are deleted automatically after the retention period. You can switch recording off at any time."
)


def ai_provider():
    return str(getattr(settings, "CALL_AI_PROVIDER", "none") or "none").strip().lower()


def ai_configured():
    """The server has a provider and key for summaries AND a key for speech-to-text. Says nothing about the org switch."""
    return ai_provider() in ("anthropic", "openai_compatible") and bool(getattr(settings, "CALL_AI_API_KEY", ""))


def stt_configured():
    return bool(getattr(settings, "CALL_STT_API_KEY", ""))


def ai_enabled():
    return get_bool("call_ai_enabled")


def encryption_ready():
    from . import crypto

    return crypto.keys_configured()


def recording_enabled():
    return get_bool("call_recording_enabled")


def recording_ready():
    """Recording can be accepted: enabled by the organisation AND the server can encrypt what it stores."""
    return recording_enabled() and encryption_ready()


def retention_days():
    return max(1, min(3650, get_int("call_recording_retention_days", 90)))


def max_recording_bytes():
    return int(getattr(settings, "RECORDING_MAX_BYTES", 25 * 1024 * 1024))


def capabilities():
    """What the paired phone may rely on. Contains no secrets."""
    return {
        "api_version": 3,
        "caller_id": True,
        "followup_purpose": True,
        "recording": {
            "server_enabled": recording_enabled(),
            "storage_ready": encryption_ready(),
            "accepting": recording_ready(),
            "consent_required": True,
            "disclosure_version": DISCLOSURE_VERSION,
            "disclosure_text": DISCLOSURE_TEXT,
            "max_bytes": max_recording_bytes(),
            "retention_days": retention_days(),
            "allowed_sources": ["oem_dialer", "default_dialer", "manual_upload"],
        },
        "ai": {
            "enabled": ai_enabled(), "provider_configured": ai_configured(), "stt_configured": stt_configured(),
            "languages": ["hi", "en", "hi-en"],
        },
    }
