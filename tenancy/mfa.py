"""TOTP (RFC 6238) for Platform Owners: secret encryption, code verification with replay protection, recovery codes, QR (SVG)."""
import base64
import hashlib
import io
import secrets

import pyotp
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.utils import timezone

from .models import PlatformOwnerMFA, PlatformOwnerRecoveryCode

ISSUER = "Growwex CRM"
STEP = 30
RECOVERY_COUNT = 10
_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"     # no 0/O/1/I/L: codes are read aloud / typed from paper


def _fernet():
    """Keys come from MFA_ENCRYPTION_KEYS (comma-separated Fernet keys, newest first, so they can be rotated). Without it a key is
    derived from SECRET_KEY: acceptable, but then rotating SECRET_KEY invalidates enrolments, which is why a dedicated key is advised."""
    raw = [k.strip() for k in getattr(settings, "MFA_ENCRYPTION_KEYS", "").split(",") if k.strip()]
    # The SECRET_KEY-derived key is always LAST: enrolments made before MFA_ENCRYPTION_KEYS was set stay readable.
    # New data is encrypted with the first key; ``manage.py rotate_mfa_keys`` re-encrypts old rows.
    raw.append(base64.urlsafe_b64encode(hashlib.sha256(("gwx-owner-mfa|" + settings.SECRET_KEY).encode()).digest()))
    return MultiFernet([Fernet(k if isinstance(k, bytes) else k.encode()) for k in raw])


def encrypt_secret(secret):
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_secret(token):
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return None


def new_secret():
    return pyotp.random_base32()          # 160 random bits from the OS CSPRNG


def provisioning_uri(user, secret):
    return pyotp.TOTP(secret, interval=STEP).provisioning_uri(name=user.get_username(), issuer_name=ISSUER)


def qr_svg(uri):
    """Inline SVG QR (no image file, no third-party request): the secret never leaves our response."""
    import qrcode
    import qrcode.image.svg
    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


def _now():
    """Indirection so tests can move the authenticator clock forward one time-step at a time."""
    return timezone.now()


def get_mfa(user):
    return PlatformOwnerMFA.objects.filter(user=user).first()


def is_enrolled(user):
    return PlatformOwnerMFA.objects.filter(user=user, is_enabled=True).exists()


def begin_enrolment(user):
    """Create (or reuse the pending) secret. An already ENABLED factor is never replaced here."""
    mfa = get_mfa(user)
    if mfa and mfa.is_enabled:
        return None
    if mfa is None:
        mfa = PlatformOwnerMFA.objects.create(user=user, secret_enc=encrypt_secret(new_secret()))
    return mfa


def _accept(mfa, code):
    """Return the accepted time-step or None. Accepts +-1 step of clock drift; a step <= last_used_step is a REPLAY and fails."""
    secret = decrypt_secret(mfa.secret_enc)
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if not secret or len(code) != 6:
        return None
    totp = pyotp.TOTP(secret, interval=STEP)
    base = int(_now().timestamp()) // STEP
    for step in (base - 1, base, base + 1):
        if step > mfa.last_used_step and secrets.compare_digest(totp.at(step * STEP), code):
            return step
    return None


def verify_totp(user, code, *, pending_ok=False):
    """True iff the code is valid now and not yet used. Atomic against two requests presenting the same code."""
    with transaction.atomic():
        mfa = PlatformOwnerMFA.objects.select_for_update().filter(user=user).first()
        if mfa is None or (not mfa.is_enabled and not pending_ok):
            return False
        step = _accept(mfa, code)
        if step is None:
            return False
        updated = PlatformOwnerMFA.objects.filter(pk=mfa.pk, last_used_step__lt=step).update(last_used_step=step)
        return bool(updated)


def confirm_enrolment(user, code):
    """Pending secret + a valid first code => enable and return the NEW recovery codes (plain, shown once)."""
    if not verify_totp(user, code, pending_ok=True):
        return None
    with transaction.atomic():
        PlatformOwnerMFA.objects.filter(user=user).update(is_enabled=True, confirmed_at=timezone.now())
        # adding an authenticator next to a passkey must not throw away codes the user already saved
        if remaining_recovery_codes(user):
            return []
        return regenerate_recovery_codes(user)


def _normalise(code):
    return "".join(ch for ch in str(code or "").upper() if ch.isalnum())


def regenerate_recovery_codes(user):
    PlatformOwnerRecoveryCode.objects.filter(user=user).delete()
    plain = []
    for _ in range(RECOVERY_COUNT):
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(10))
        plain.append(f"{raw[:5]}-{raw[5:]}")
        PlatformOwnerRecoveryCode.objects.create(user=user, code_hash=make_password(raw))
    return plain


def use_recovery_code(user, code):
    """Single use: the row is claimed with a conditional UPDATE, so two simultaneous submissions cannot both succeed."""
    norm = _normalise(code)
    if len(norm) != 10:
        return False
    for row in PlatformOwnerRecoveryCode.objects.filter(user=user, used_at__isnull=True):
        if check_password(norm, row.code_hash):
            return bool(PlatformOwnerRecoveryCode.objects.filter(pk=row.pk, used_at__isnull=True).update(used_at=timezone.now()))
    return False


def remaining_recovery_codes(user):
    return PlatformOwnerRecoveryCode.objects.filter(user=user, used_at__isnull=True).count()


def disable(user):
    """Remove the factor and bump nothing else: callers audit and end the session. Deleting the row also invalidates old sessions."""
    PlatformOwnerRecoveryCode.objects.filter(user=user).delete()
    PlatformOwnerMFA.objects.filter(user=user).delete()
