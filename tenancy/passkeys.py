"""WebAuthn ceremonies. All cryptographic verification is done by the maintained ``webauthn`` (py_webauthn) library."""
import json

from django.conf import settings
from django.utils import timezone
from webauthn import (generate_authentication_options, generate_registration_options, options_to_json,
                      verify_authentication_response, verify_registration_response)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.structs import (AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
                                      ResidentKeyRequirement, UserVerificationRequirement)

from . import factors, security

SESSION_CHALLENGE = "gwx.webauthn.challenge"
CHALLENGE_SECONDS = 300


class PasskeyError(Exception):
    pass


def config():
    """(rp_id, origins) from the environment. None when not configured: passkeys are then OFF (no guessing from Host)."""
    rp_id = getattr(settings, "WEBAUTHN_RP_ID", "").strip()
    origins = [o.strip().rstrip("/") for o in getattr(settings, "WEBAUTHN_ALLOWED_ORIGINS", "").split(",") if o.strip()]
    if not rp_id and not origins and settings.DEBUG:
        rp_id, origins = "localhost", ["http://localhost:8000"]
    return (rp_id, origins) if rp_id and origins else None


def _need_config():
    conf = config()
    if not conf:
        raise PasskeyError("Passkeys are not configured on this server.")
    return conf


def _remember(request, challenge, purpose):
    request.session[SESSION_CHALLENGE] = {"c": bytes_to_base64url(challenge), "p": purpose, "uid": request.user.pk, "at": security.now()}


def _take(request, purpose):
    """Single use: the challenge is removed whether or not verification then succeeds."""
    data = request.session.pop(SESSION_CHALLENGE, None)
    request.session.save()
    if not data or data.get("p") != purpose or data.get("uid") != request.user.pk:
        raise PasskeyError("The security request is missing or was already used. Please try again.")
    if security.now() - data.get("at", 0) > CHALLENGE_SECONDS:
        raise PasskeyError("The security request expired. Please try again.")
    return base64url_to_bytes(data["c"])


def _descriptors(user, rp_id):
    return [PublicKeyCredentialDescriptor(id=base64url_to_bytes(c.credential_id)) for c in factors.passkeys_of(user).filter(rp_id=rp_id)]


def registration_options(request):
    rp_id, _ = _need_config()
    user = request.user
    opts = generate_registration_options(
        rp_id=rp_id, rp_name=getattr(settings, "WEBAUTHN_RP_NAME", "Growwex CRM"),
        user_id=f"gwx-{user.pk}".encode(), user_name=user.get_username(),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED, user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=_descriptors(user, rp_id))
    _remember(request, opts.challenge, "register")
    return json.loads(options_to_json(opts))


def register(request, credential, name):
    rp_id, origins = _need_config()
    challenge = _take(request, "register")
    try:
        v = verify_registration_response(credential=credential, expected_challenge=challenge, expected_rp_id=rp_id,
                                         expected_origin=origins, require_user_verification=True)
    except Exception as exc:
        raise PasskeyError("The passkey could not be verified.") from exc
    from .models import WebAuthnCredential
    cid = bytes_to_base64url(v.credential_id)
    if WebAuthnCredential.objects.filter(credential_id=cid).exists():
        raise PasskeyError("That passkey is already registered.")
    return WebAuthnCredential.objects.create(
        user=request.user, credential_id=cid, public_key=bytes_to_base64url(v.credential_public_key),
        sign_count=v.sign_count, rp_id=rp_id, name=(name or "").strip()[:60] or "Passkey",
        device_type=str(getattr(v.credential_device_type, "value", v.credential_device_type))[:20], backed_up=v.credential_backed_up)


def authentication_options(request, purpose):
    rp_id, _ = _need_config()
    allow = _descriptors(request.user, rp_id)
    if not allow:
        raise PasskeyError("No passkey is registered for this address.")
    opts = generate_authentication_options(rp_id=rp_id, allow_credentials=allow, user_verification=UserVerificationRequirement.REQUIRED)
    _remember(request, opts.challenge, purpose)
    return json.loads(options_to_json(opts))


def authenticate_passkey(request, credential, purpose):
    rp_id, origins = _need_config()
    challenge = _take(request, purpose)
    row = factors.passkeys_of(request.user).filter(rp_id=rp_id, credential_id=str((credential or {}).get("id", ""))).first()
    if row is None:
        raise PasskeyError("That passkey is not registered to this account.")
    try:
        v = verify_authentication_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origins,
            credential_public_key=base64url_to_bytes(row.public_key), credential_current_sign_count=row.sign_count,
            require_user_verification=True)
    except Exception as exc:
        raise PasskeyError("The passkey could not be verified.") from exc
    row.sign_count, row.last_used_at = v.new_sign_count, timezone.now()
    row.save(update_fields=["sign_count", "last_used_at"])
    return row
