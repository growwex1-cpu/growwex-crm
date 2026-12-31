"""
Workload classes and admission control.

Rule that cannot be bent: ONLY safe, read-only (GET/HEAD) requests to routes explicitly classified HEAVY can ever be
deferred, and only while the audited "defer_heavy_requests" mitigation is active. Everything that writes (any
non-GET method), authentication, lead creation, call synchronisation, attendance and activity signals are CRITICAL and
are never delayed, reordered or dropped by this module. Unknown routes default to INTERACTIVE (never shed) and are
reported by `manage.py ops_inventory` so a person classifies them.

Fairness: while deferring, one in every `shed_admit_every` heavy requests is admitted (deterministic round-robin per
process), so a heavy request is never starved indefinitely; and deferral is time-boxed by the mitigation's expiry.
"""
import threading

from django.http import HttpResponse
from django.urls import Resolver404, resolve

CRITICAL, INTERACTIVE, HEAVY, BACKGROUND = "critical", "interactive", "heavy", "background"

CRITICAL_ROUTES = frozenset({
    "login", "logout", "register", "razorpay_webhook", "password_reset", "password_reset_done", "password_reset_confirm",
    "password_reset_complete", "email_verify", "healthz",
    "api_lead_create", "api_calling_pair", "api_calling_sync", "api_staff_activity_live_call",
    "activity_signal", "attendance", "attendance_start", "attendance_end", "attendance_device_enroll",
    "lunch_start", "lunch_end", "attendance_status", "lunch_notice_dismiss",
    "whatsapp_webhook",                       # Meta -> Growwex inbound webhook: must always be accepted (durable inbox)
    "followup_complete",
    # Phase 3 smart calling: the phone's live calling APIs are never delayed or shed (caller ID, call events, consent, recording upload)
    "api_calling_v3_lookup", "api_calling_v3_followup", "api_calling_v3_events", "api_calling_v3_consent",
    "api_calling_v3_recordings", "api_calling_v3_transcripts",
    "lead_create", "lead_edit", "lead_action", "lead_delete", "contact_create", "contact_edit", "contact_action",
    "contact_delete", "bulk_action", "import_start", "import_undo",
    "mfa_challenge", "mfa_enrol", "mfa_logout", "reauth", "passkey_register_options", "passkey_register_verify", "passkey_auth_options", "passkey_auth_verify",    # Platform Owner sign-in steps: never shed, or an owner could be locked out mid-login
})
HEAVY_ROUTES = frozenset({
    "leads_export", "contacts_export", "staff_attendance_export", "import_errors",
    "reports", "reports_export", "bi_data", "performance", "document_analytics", "calling_dashboard", "audit_log",
    "staff_attendance", "attendance_events",
})
# Background = polled / secondary requests whose absence is harmless and that clients retry on their own:
#  * dashboard_widget      below-the-fold dashboard cards, fetched lazily; the card shows "busy - Retry" on a 503
#  * api_automation_*      scheduled n8n reads/acks (n8n retries 3x, then runs again on its next schedule)
BACKGROUND_ROUTES = frozenset({
    "import_progress", "job_detail", "api_staff_activity_status",
    "dashboard_widget", "api_automation_followups_due", "api_automation_sync_health", "api_automation_ack",
})
INTERACTIVE_ROUTES = frozenset({
    "org_dashboard", "api_key_issue", "api_key_revoke",      # organisation admin dashboard (tenancy)
    "organisations", "organisation_create", "organisation_detail", "organisation_edit", "organisation_status",
    "organisation_subscription", "organisation_users", "membership_action", "users", "subscriptions", "packages",
    "package_create", "package_edit", "payments", "demos", "demo_decide", "request_demo", "finance", "finance_reverse", "prices", "price_toggle", "coupons", "coupon_toggle", "activity", "settings", "org_logo",        # platform console (tenancy)
    "workspace_open", "workspace_go", "invoice_new", "invoice_edit", "invoice_delete", "invoice_email", "invoice_payment_link", "invoice_receipt_email", "invoice_payment_add", "invoice_payment_reverse", "invoice_settings", "invoice_customer_new", "invoice_customer_edit", "invite_accept", "invitations", "invitation_revoke", "calling_device_revoke", "api_calling_rotate", "password_change", "passkey_rename", "invoices", "invoice_detail", "invoice_pdf", "invoice_customers", "passkey_revoke", "session_revoke", "sessions_revoke_others", "workspace_exit",      # platform console (tenancy): audited organisation switching
    "security", "mfa_recovery_codes", "mfa_regenerate", "mfa_disable",      # Platform Owner account security pages
    "deferred_export_download",
    "api_calling_v3_capabilities", "api_calling_v3_call_status", "api_calling_v3_recording_meta",      # Phase 3 reads
    "smartcall_settings", "smartcall_attempt", "lead_call_history", "contact_call_history", "call_recording_audio",
    "call_recording_delete", "call_transcript", "call_summary_edit",                                   # Phase 3 web
    "role_list", "role_create", "role_edit", "role_toggle", "role_delete",
    "overview", "module", "design_system", "robots_txt", "sitemap_xml",
    "whatsapp_cloud_api", "whatsapp_save", "whatsapp_test", "whatsapp_verify_token", "whatsapp_forward_retry",
    "whatsapp_forward_dispatch", "whatsapp_forward_discard", "whatsapp_send_template", "whatsapp_send_text",
    "all_leads", "api_calling_daily", "assignee_suggest", "attendance_device_new", "attendance_device_revoke",
    "attendance_devices", "attendance_event_review", "attendance_override", "bulk_assign", "calling_device_delete",
    "calling_device_pair", "calling_device_toggle", "calling_devices", "calling_privileged_number_toggle",
    "calling_privileged_numbers", "contact_detail", "contact_lazy_panel", "contacts", "dashboard",
    "document_settings", "followups", "holiday_create", "holiday_delete", "holiday_edit", "holiday_list",
    "holiday_toggle", "import_detail", "import_list", "import_map", "import_new", "import_revalidate",
    "import_review", "lead_detail", "lead_lazy_panel", "my_leads", "ops_dashboard", "profile", "segment_add_contact",
    "segment_create", "segment_delete", "segment_detail", "segment_edit", "segment_list", "segment_remove_contact",
    "settings_page", "staff_activity", "staff_add", "staff_attendance_correct", "staff_attendance_detail",
    "staff_delete", "staff_detail", "staff_edit", "staff_list", "staff_remove", "staff_toggle_status",
    # added by the dynamic-requirements / credentials upgrade
    "webhook_create", "webhook_save", "webhook_test", "webhook_delete",     # Settings > Integrations > n8n (admin POSTs)
    "requirements_admin", "requirement_category_new", "requirement_category_edit", "requirement_new", "requirement_edit",
    "requirement_field_new", "requirement_field_edit", "requirement_field_delete", "requirement_toggle", "staff_credentials",
})   # everything else today: normal interactive pages (never shed)

_lock = threading.Lock()
_counter = {"n": 0, "f": 0}
shed_total = {"count": 0}


def classify(url_name, method="GET"):
    if url_name in CRITICAL_ROUTES:
        return CRITICAL
    if method not in ("GET", "HEAD"):
        return CRITICAL if url_name else INTERACTIVE      # a write is never treated as deferrable
    if url_name in HEAVY_ROUTES:
        return HEAVY
    if url_name in BACKGROUND_ROUTES:
        return BACKGROUND
    return INTERACTIVE


def classified_names():
    return CRITICAL_ROUTES | HEAVY_ROUTES | BACKGROUND_ROUTES | INTERACTIVE_ROUTES


def reset():
    with _lock:
        _counter["n"] = 0
        _counter["f"] = 0
        shed_total["count"] = 0


def admit_heavy(admit_every):
    """Deterministic fair-share: True for 1 in `admit_every` calls."""
    with _lock:
        _counter["n"] += 1
        return _counter["n"] % max(1, int(admit_every)) == 0


def admit_fraction(fraction):
    """Deterministic admission of `fraction` (0..1) of calls: admitted when floor(n*f) increases (no randomness, no clumping)."""
    with _lock:
        _counter["f"] = _counter.get("f", 0) + 1
        n = _counter["f"]
        return int(n * fraction) > int((n - 1) * fraction)


def admit(state):
    """state is actions.shed_state(): ("shed", admit_every) or ("recover", fraction)."""
    kind, value = state
    return admit_heavy(value) if kind == "shed" else admit_fraction(value)


# Exports are never answered with a 503 when they can be QUEUED instead (crm/deferred.py): the view decides.
DEFERRABLE_ROUTES = frozenset({"leads_export", "contacts_export"})


def should_defer_export(request, actions):
    """True when this export should be queued now (pressure is on and the fair share did not admit it)."""
    try:
        state = actions.shed_state()
        return state is not None and not admit(state)
    except Exception:  # noqa: BLE001
        return False


def check(request, actions, policy):
    """Returns a 503 response when this request may be deferred right now, else None. Never raises."""
    try:
        if request.method not in ("GET", "HEAD"):
            return None
        state = actions.shed_state()
        if state is None:
            return None
        try:
            name = resolve(request.path_info).url_name
        except Resolver404:
            return None
        if classify(name, request.method) != HEAVY:
            return None
        from .. import deferred

        if name in DEFERRABLE_ROUTES and deferred.enabled():
            return None                    # the export view queues it (bounded, durable) instead of refusing
        if admit(state):
            return None
        with _lock:
            shed_total["count"] += 1
        from ..error_views import busy_response

        return busy_response(request, "The server is busy with other work. This report/download is temporarily deferred - "
                                      "please retry in about 30 seconds.", retry_after=30, reason="admission_control")
    except Exception:  # noqa: BLE001 - admission control must never break a request
        return None
