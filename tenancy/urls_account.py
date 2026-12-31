from django.urls import path

from . import views_security as sec

app_name = "account"
urlpatterns = [
    path("", sec.security_home, name="security"),
    path("mfa/challenge/", sec.challenge, name="mfa_challenge"),
    path("mfa/enrol/", sec.enrol, name="mfa_enrol"),
    path("mfa/recovery-codes/", sec.recovery_codes, name="mfa_recovery_codes"),
    path("mfa/regenerate/", sec.regenerate, name="mfa_regenerate"),
    path("mfa/disable/", sec.disable, name="mfa_disable"),
    path("mfa/logout/", sec.mfa_logout, name="mfa_logout"),
    path("reauth/", sec.reauth, name="reauth"),
    path("passkeys/register/options/", sec.passkey_register_options, name="passkey_register_options"),
    path("passkeys/register/verify/", sec.passkey_register_verify, name="passkey_register_verify"),
    path("passkeys/auth/options/", sec.passkey_auth_options, name="passkey_auth_options"),
    path("passkeys/auth/verify/", sec.passkey_auth_verify, name="passkey_auth_verify"),
    path("passkeys/<int:pk>/rename/", sec.passkey_rename, name="passkey_rename"),
    path("passkeys/<int:pk>/revoke/", sec.passkey_revoke, name="passkey_revoke"),
    path("sessions/<int:pk>/revoke/", sec.session_revoke, name="session_revoke"),
    path("sessions/revoke-others/", sec.sessions_revoke_others, name="sessions_revoke_others"),
]
