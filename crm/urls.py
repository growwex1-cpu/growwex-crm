from django.contrib.auth import views as auth_views
from tenancy.demo import request_demo
from tenancy.razorpay import webhook as razorpay_webhook
from django.urls import path

from .smartcalls import api as smart_api, views as smart_views
from . import api, api_automation, calling_api, views, views_auth, views_password, views_credentials, views_requirements, views_roles, views_admin, views_reports, views_attendance, views_calling, views_contacts, views_import, views_holidays, views_segments, views_staff_attendance, views_activity, views_ops, views_integrations, staff_activity_api

urlpatterns = [
    # Auth
    path("request-demo/", request_demo, name="request_demo"),
    path("api/payments/razorpay/webhook/", razorpay_webhook, name="razorpay_webhook"),
    path("login/", views.login_view, name="login"),
    path("register/", views.register_view, name="register"),
    path("logout/", views.logout_view, name="logout"),
    path("password-change/", views_password.ChangePasswordView.as_view(), name="password_change"),
    path("profile/", views.profile_view, name="profile"),

    path("staff/<int:user_id>/credentials/", views_credentials.staff_credentials, name="staff_credentials"),

    # Settings > Requirements (admin-configurable requirement catalogue)
    path("settings/requirements/", views_requirements.requirements_admin, name="requirements_admin"),
    path("settings/requirements/category/new/", views_requirements.category_edit, name="requirement_category_new"),
    path("settings/requirements/category/<int:pk>/", views_requirements.category_edit, name="requirement_category_edit"),
    path("settings/requirements/item/new/", views_requirements.requirement_edit, name="requirement_new"),
    path("settings/requirements/item/<int:pk>/", views_requirements.requirement_edit, name="requirement_edit"),
    path("settings/requirements/field/new/", views_requirements.field_edit, name="requirement_field_new"),
    path("settings/requirements/field/<int:pk>/", views_requirements.field_edit, name="requirement_field_edit"),
    path("settings/requirements/field/<int:pk>/delete/", views_requirements.field_delete, name="requirement_field_delete"),
    path("settings/requirements/<str:kind>/<int:pk>/toggle/", views_requirements.toggle_active, name="requirement_toggle"),

    # Forgot password: token-verified, e-mail delivered by n8n (crm/views_auth.py, crm/auth_tokens.py).
    # URL names are unchanged, so every existing link / redirect / template keeps working.
    path("password-reset/", views_auth.password_reset_request, name="password_reset"),
    path("password-reset/done/", views_auth.password_reset_done, name="password_reset_done"),
    path("password-reset/confirm/<str:token>/", views_auth.password_reset_confirm, name="password_reset_confirm"),
    path("password-reset/complete/", views_auth.password_reset_complete, name="password_reset_complete"),
    path("verify-email/<str:token>/", views_auth.email_verify, name="email_verify"),

    # API — n8n → Django (see crm/api.py)
    path("api/leads/create/", api.create_lead, name="api_lead_create"),

    # API — Android companion app + n8n calling report (see crm/calling_api.py)
    path("api/automation/followups-due/", api_automation.followups_due, name="api_automation_followups_due"),
    path("api/automation/sync-health/", api_automation.sync_health, name="api_automation_sync_health"),
    path("api/automation/ack/", api_automation.ack, name="api_automation_ack"),
    path("api/calling/pair/", calling_api.pair_device, name="api_calling_pair"),
    path("api/calling/token/rotate/", calling_api.rotate_token, name="api_calling_rotate"),
    path("api/calling/sync/", calling_api.sync_calls, name="api_calling_sync"),
    path("api/calling/daily/", calling_api.daily_report, name="api_calling_daily"),
    # API v3 — Growwex Caller smart calling (additive; v2 sync above is untouched). See crm/smartcalls/api.py
    path("api/calling/v3/capabilities/", smart_api.capabilities, name="api_calling_v3_capabilities"),
    path("api/calling/v3/lookup/", smart_api.lookup, name="api_calling_v3_lookup"),
    path("api/calling/v3/followup/", smart_api.followup, name="api_calling_v3_followup"),
    path("api/calling/v3/events/", smart_api.events, name="api_calling_v3_events"),
    path("api/calling/v3/consent/", smart_api.consent, name="api_calling_v3_consent"),
    path("api/calling/v3/recordings/", smart_api.upload_recording, name="api_calling_v3_recordings"),
    path("api/calling/v3/recordings/<int:recording_id>/", smart_api.recording_meta, name="api_calling_v3_recording_meta"),
    path("api/calling/v3/transcripts/", smart_api.upload_transcript, name="api_calling_v3_transcripts"),
    path("api/calling/v3/call-status/", smart_api.call_status, name="api_calling_v3_call_status"),
    # API — Android Staff Activity live-call + warning channel (separate from calling sync; see crm/staff_activity_api.py)
    path("api/staff-activity/live-call/", staff_activity_api.live_call_event, name="api_staff_activity_live_call"),
    path("api/staff-activity/status/", staff_activity_api.device_status, name="api_staff_activity_status"),

    # Staff attendance (Start Day / End Day) — POST-only actions, server-side state
    path("attendance/", views_attendance.attendance_page, name="attendance"),
    path("attendance/start/", views_attendance.attendance_start, name="attendance_start"),
    path("attendance/end/", views_attendance.attendance_end, name="attendance_end"),
    path("attendance/status/", views_attendance.attendance_status, name="attendance_status"),
    path("attendance/lunch-notice/dismiss/", views_attendance.lunch_notice_dismiss, name="lunch_notice_dismiss"),
    path("attendance/device/enroll/", views_attendance.attendance_device_enroll, name="attendance_device_enroll"),
    # Attendance verification - admin only (real permission checks, not hidden links)
    path("attendance/events/", views_attendance.admin_events, name="attendance_events"),
    path("attendance/events/<int:event_id>/review/", views_attendance.admin_event_review, name="attendance_event_review"),
    path("attendance/override/", views_attendance.admin_override_start, name="attendance_override"),
    path("attendance/devices/", views_attendance.admin_devices, name="attendance_devices"),
    path("attendance/devices/new/", views_attendance.admin_device_new, name="attendance_device_new"),
    path("attendance/devices/<int:device_id>/revoke/", views_attendance.admin_device_revoke, name="attendance_device_revoke"),

    # Staff Attendance admin dashboard (Feature 6) - admin only, enforced in the views
    path("staff-attendance/", views_staff_attendance.staff_attendance, name="staff_attendance"),
    path("staff-attendance/export/", views_staff_attendance.staff_attendance_export, name="staff_attendance_export"),
    path("staff-attendance/<int:pk>/", views_staff_attendance.staff_attendance_detail, name="staff_attendance_detail"),
    path("staff-attendance/<int:pk>/correct/", views_staff_attendance.staff_attendance_correct, name="staff_attendance_correct"),

    # Staff CRM activity monitoring (mobile heartbeat / inactivity) + lunch
    path("activity/signal/", views_activity.activity_signal, name="activity_signal"),
    path("activity/lunch/start/", views_activity.lunch_start, name="lunch_start"),
    path("activity/lunch/end/", views_activity.lunch_end, name="lunch_end"),
    path("staff-activity/", views_activity.staff_activity_board, name="staff_activity"),

    # Holidays - admin only, enforced in the views (admin_required -> 403 for staff)
    path("holidays/", views_holidays.holiday_list, name="holiday_list"),
    path("holidays/new/", views_holidays.holiday_create, name="holiday_create"),
    path("holidays/<int:pk>/edit/", views_holidays.holiday_edit, name="holiday_edit"),
    path("holidays/<int:pk>/delete/", views_holidays.holiday_delete, name="holiday_delete"),
    path("holidays/<int:pk>/toggle/", views_holidays.holiday_toggle, name="holiday_toggle"),

    # CRM — dashboard + leads
    path("", views.dashboard, name="dashboard"),
    path("dashboard/widget/<str:name>/", views.dashboard_widget, name="dashboard_widget"),
    path("leads/add/", views.lead_create, name="lead_create"),
    path("leads/all/", views.all_leads, name="all_leads"),
    path("leads/mine/", views.my_leads, name="my_leads"),
    path("leads/assignee-suggest/", views.assignee_suggest, name="assignee_suggest"),
    path("leads/follow-ups/", views.followups, name="followups"),
    path("follow-ups/<str:kind>/<int:pk>/done/", views.followup_complete, name="followup_complete"),
    path("leads/export/", views_contacts.leads_export, name="leads_export"),
    path("leads/<int:lead_id>/", views.lead_detail, name="lead_detail"),
    path("leads/<int:lead_id>/panel/<str:panel>/", views.lead_lazy_panel, name="lead_lazy_panel"),
    path("leads/<int:lead_id>/action/", views.lead_action, name="lead_action"),
    path("leads/<int:lead_id>/edit/", views.lead_edit, name="lead_edit"),
    path("leads/<int:lead_id>/delete/", views.lead_delete, name="lead_delete"),
    path("reports/", views_reports.reports, name="reports"),
    path("reports/export/", views_reports.reports_export, name="reports_export"),
    path("reports/data/", views_reports.bi_data, name="bi_data"),
    path("settings/", views_admin.settings_page, name="settings_page"),
    # Settings > Integrations > n8n Automation (POST only, "Change settings" permission, CSRF-protected)
    path("settings/integrations/n8n/new/", views_integrations.webhook_create, name="webhook_create"),
    path("settings/integrations/n8n/<slug:key>/save/", views_integrations.webhook_save, name="webhook_save"),
    path("settings/integrations/n8n/<slug:key>/test/", views_integrations.webhook_test, name="webhook_test"),
    path("settings/integrations/n8n/<slug:key>/delete/", views_integrations.webhook_delete, name="webhook_delete"),

    # Calling Analytics (Android companion app)
    path("calling/", views_calling.calling_dashboard, name="calling_dashboard"),
    path("calling/smart-settings/", smart_views.smart_settings, name="smartcall_settings"),
    path("calls/attempt/<str:kind>/<int:pk>/", smart_views.attempt, name="smartcall_attempt"),
    path("leads/<int:lead_id>/calls/", smart_views.lead_call_history, name="lead_call_history"),
    path("contacts/<int:contact_id>/calls/", smart_views.contact_call_history, name="contact_call_history"),
    path("calls/recordings/<int:recording_id>/audio/", smart_views.recording_audio, name="call_recording_audio"),
    path("calls/recordings/<int:recording_id>/delete/", smart_views.recording_delete, name="call_recording_delete"),
    path("calls/<int:call_id>/transcript/", smart_views.call_transcript, name="call_transcript"),
    path("calls/<int:call_id>/summary/", smart_views.summary_edit, name="call_summary_edit"),
    path("calling/devices/", views_calling.device_list, name="calling_devices"),
    path("calling/devices/pair/", views_calling.device_pair_new, name="calling_device_pair"),
    path("calling/devices/<int:device_id>/toggle/", views_calling.device_toggle, name="calling_device_toggle"),
    path("calling/devices/<int:device_id>/revoke/", views_calling.device_revoke, name="calling_device_revoke"),
    path("calling/devices/<int:device_id>/delete/", views_calling.device_delete, name="calling_device_delete"),
    path("calling/privileged-numbers/", views_calling.privileged_numbers, name="calling_privileged_numbers"),
    path("calling/privileged-numbers/<int:number_id>/toggle/", views_calling.privileged_number_toggle, name="calling_privileged_number_toggle"),

    # Segments
    path("segments/", views_segments.segment_list, name="segment_list"),
    path("segments/new/", views_segments.segment_create, name="segment_create"),
    path("segments/<int:segment_id>/", views_segments.segment_detail, name="segment_detail"),
    path("segments/<int:segment_id>/edit/", views_segments.segment_edit, name="segment_edit"),
    path("segments/<int:segment_id>/delete/", views_segments.segment_delete, name="segment_delete"),
    path("segments/<int:segment_id>/remove/<int:contact_id>/", views_segments.segment_remove_contact, name="segment_remove_contact"),
    path("contacts/<int:contact_id>/add-to-segment/", views_segments.segment_add_contact_form, name="segment_add_contact"),

    # Contacts
    path("contacts/", views_contacts.contacts_list, name="contacts"),
    path("contacts/add/", views_contacts.contact_create, name="contact_create"),
    path("contacts/export/", views_contacts.contacts_export, name="contacts_export"),
    path("contacts/<int:contact_id>/", views_contacts.contact_detail, name="contact_detail"),
    path("contacts/<int:contact_id>/edit/", views_contacts.contact_edit, name="contact_edit"),
    path("contacts/<int:contact_id>/panel/<str:panel>/", views_contacts.contact_lazy_panel, name="contact_lazy_panel"),
    path("contacts/<int:contact_id>/action/", views_contacts.contact_action, name="contact_action"),
    path("contacts/<int:contact_id>/delete/", views_contacts.contact_delete, name="contact_delete"),

    # Operations: autonomous reliability manager (admin-only dashboard) + public liveness probe
    path("ops/", views_ops.ops_dashboard, name="ops_dashboard"),
    path("healthz/", views_ops.healthz, name="healthz"),

    # Bulk actions + jobs
    path("bulk/<str:model_name>/", views_contacts.bulk_action, name="bulk_action"),
    path("assign/", views_contacts.bulk_assign_page, name="bulk_assign"),
    path("jobs/<int:job_id>/", views_contacts.job_detail, name="job_detail"),
    path("jobs/<int:job_id>/download/", views_contacts.deferred_export_download, name="deferred_export_download"),

    # Admin — import data
    path("imports/", views_import.import_list, name="import_list"),
    path("imports/new/", views_import.import_new, name="import_new"),
    path("imports/<int:batch_id>/", views_import.import_detail, name="import_detail"),
    path("imports/<int:batch_id>/map/", views_import.import_map, name="import_map"),
    path("imports/<int:batch_id>/progress/", views_import.import_progress, name="import_progress"),
    path("imports/<int:batch_id>/start/", views_import.import_start, name="import_start"),
    path("imports/<int:batch_id>/revalidate/", views_import.import_revalidate, name="import_revalidate"),
    path("imports/<int:batch_id>/undo/", views_import.import_undo, name="import_undo"),
    path("imports/<int:batch_id>/review/", views_import.import_review, name="import_review"),
    path("imports/<int:batch_id>/errors/", views_import.import_errors, name="import_errors"),

    # Admin — settings, checklist, audit, analytics
    path("settings/documents/", views_admin.document_settings, name="document_settings"),
    path("audit-log/", views_admin.audit_log, name="audit_log"),
    path("analytics/", views_reports.performance, name="performance"),
    path("analytics/documents/", views_admin.document_analytics, name="document_analytics"),

    # Admin — staff management
    path("staff/", views.staff_list, name="staff_list"),
    path("staff/add/", views.staff_add, name="staff_add"),
    path("staff/<int:user_id>/", views_admin.staff_detail, name="staff_detail"),
    path("staff/<int:user_id>/edit/", views.staff_edit, name="staff_edit"),
    path("staff/<int:user_id>/remove/", views.staff_remove, name="staff_remove"),
    path("staff/<int:user_id>/delete/", views.staff_delete, name="staff_delete"),
    path("staff/<int:user_id>/toggle-status/", views.staff_toggle_status, name="staff_toggle_status"),

    # Roles & permissions
    path("roles/", views_roles.role_list, name="role_list"),
    path("roles/new/", views_roles.role_create, name="role_create"),
    path("roles/<int:role_id>/", views_roles.role_edit, name="role_edit"),
    path("roles/<int:role_id>/toggle/", views_roles.role_toggle, name="role_toggle"),
    path("roles/<int:role_id>/delete/", views_roles.role_delete, name="role_delete"),
]
