"""Recording storage: validate -> encrypt -> private tenant storage; authenticated read; delete; retention; audit."""
import hashlib
import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from tenancy import storage
from crm.models import CallAudit, CallRecord, CallRecording

from . import config, crypto

logger = logging.getLogger("crm.smartcalls")

ALLOWED_MIME = {
    "audio/mp4", "audio/m4a", "audio/x-m4a", "audio/aac", "audio/mpeg", "audio/mp3", "audio/ogg", "audio/opus", "audio/amr",
    "audio/3gpp", "audio/3gpp2", "audio/wav", "audio/x-wav", "audio/webm", "audio/flac",
}
SOURCES = {"oem_dialer", "default_dialer", "manual_upload"}


class UploadRefused(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def looks_like_audio(data: bytes) -> bool:
    """Cheap signature check so an HTML/script/executable body cannot be stored as 'audio'. Not a codec validator."""
    h = data[:16]
    if len(h) < 4:
        return False
    return (h[4:8] == b"ftyp" or h[:3] == b"ID3" or h[:4] in (b"OggS", b"RIFF", b"fLaC", b"\x1a\x45\xdf\xa3")
            or h[:5] == b"#!AMR" or (h[0] == 0xFF and (h[1] & 0xE0) == 0xE0))


def audit(action, actor=None, call=None, recording=None, ip=None, detail=""):
    try:
        CallAudit.objects.create(action=action, actor=actor if getattr(actor, "pk", None) else None, call=call,
                                 recording=recording, ip=ip or None, detail=detail[:200])
    except Exception:  # noqa: BLE001 - an audit write must never take the request down; it is logged instead
        logger.exception("[SMARTCALL] audit write failed action=%s", action)


def store(*, call, staff, consent, data, sha256_claimed, mime, duration, source, customer_informed, actor=None, ip=None):
    """Store one recording. Returns (CallRecording, created). Raises UploadRefused. Idempotent per (call, sha256)."""
    if not config.recording_ready():
        raise UploadRefused("recording_disabled", "Recording is not enabled for this organisation.", 403)
    if consent is None:
        raise UploadRefused("consent_required", "Recording consent has not been given on this device.", 403)
    if not customer_informed:
        raise UploadRefused("customer_not_informed", "The recording was not confirmed as disclosed to the other party.", 403)
    if source not in SOURCES:
        raise UploadRefused("invalid_source", "Unknown recording source.")
    mime = (mime or "").split(";")[0].strip().lower()
    if mime not in ALLOWED_MIME:
        raise UploadRefused("invalid_mime", "Unsupported audio type.", 415)
    if not data:
        raise UploadRefused("empty_file", "The recording is empty.")
    if len(data) > config.max_recording_bytes():
        raise UploadRefused("too_large", "The recording is larger than the allowed size.", 413)
    if not looks_like_audio(data):
        raise UploadRefused("not_audio", "The file does not look like audio.", 415)
    digest = hashlib.sha256(data).hexdigest()
    if sha256_claimed and sha256_claimed.lower() != digest:
        raise UploadRefused("checksum_mismatch", "The uploaded bytes do not match the checksum (retry the upload).", 422)

    existing = CallRecording.objects.filter(call=call, sha256=digest).first()
    if existing is not None and existing.status == CallRecording.STATUS_STORED:
        return existing, False

    org_id = call.organization_id
    key = storage.put(org_id, "recordings", f"call-{call.pk}.bin", crypto.encrypt(data))
    now = timezone.now()
    try:
        with transaction.atomic():
            rec = CallRecording.objects.create(
                call=call, staff=staff, storage_key=key, size_bytes=len(data), sha256=digest, mime_type=mime,
                duration_seconds=max(0, min(int(duration or 0), 86_400)), source=source, consent=consent,
                customer_informed=True, retention_until=now + timezone.timedelta(days=config.retention_days()),
            )
    except IntegrityError:
        # lost a race with the same upload: keep the winner, drop the bytes we just wrote
        try:
            storage.delete(org_id, key)
        except Exception:  # noqa: BLE001
            logger.exception("[SMARTCALL] orphan recording object could not be removed")
        return CallRecording.objects.get(call=call, sha256=digest), False
    audit("upload", actor=actor or staff, call=call, recording=rec, ip=ip, detail=f"source={source} bytes={len(data)}")
    return rec, True


def read_plaintext(rec):
    """Decrypted audio bytes of a stored recording (the caller has ALREADY authorised the access)."""
    if not rec.is_available:
        raise FileNotFoundError("recording is not available")
    with storage.open_file(rec.organization_id, rec.storage_key) as fh:
        return crypto.decrypt(fh.read())


def delete(rec, actor=None, ip=None, reason="deleted", action="delete"):
    """Remove the stored object and mark the row deleted (the metadata row stays for the audit trail). Idempotent."""
    if rec.status == CallRecording.STATUS_DELETED:
        return False
    key = rec.storage_key
    try:
        if key:
            storage.delete(rec.organization_id, key)
    except Exception:  # noqa: BLE001 - a missing object must not block marking it deleted
        logger.warning("[SMARTCALL] storage object for recording %s could not be removed", rec.pk)
    CallRecording.objects.filter(pk=rec.pk).update(
        status=CallRecording.STATUS_DELETED, storage_key="", deleted_at=timezone.now(),
        deleted_by=actor if getattr(actor, "pk", None) else None)
    audit(action, actor=actor, call=rec.call, recording=rec, ip=ip, detail=reason)
    return True


def purge_expired(now=None, limit=500):
    """Retention: delete every stored recording past its retention date. Returns the number deleted."""
    now = now or timezone.now()
    n = 0
    qs = CallRecording.objects.filter(status=CallRecording.STATUS_STORED, retention_until__lt=now).select_related("call")[:limit]
    for rec in qs:
        if delete(rec, actor=None, reason="retention", action="purge"):
            n += 1
    return n
