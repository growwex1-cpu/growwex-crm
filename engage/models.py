"""
Engage AI persistence (Phase 03: WhatsApp Cloud API foundation).

Single-tenant today. WhatsAppConfig.workspace_key is the seam where a future organisation FK would attach; NO tenant
isolation exists or is claimed. Customer data is kept minimal: no raw webhook payloads are stored, inbound text is kept
only on the message row, and CRM contacts are linked (never copied or created).
"""
from django.conf import settings
from django.db import models
from tenancy.base import TenantModel


class WhatsAppConfig(TenantModel):
    """One row per workspace. Secrets are stored only as Fernet ciphertext (see engage.whatsapp.crypto)."""
    STATUS_UNKNOWN, STATUS_CONNECTED, STATUS_ERROR = "unknown", "connected", "error"

    workspace_key = models.CharField(max_length=40, default="default")
    waba_id = models.CharField(max_length=30, blank=True)
    phone_number_id = models.CharField(max_length=30, blank=True)
    app_id = models.CharField(max_length=30, blank=True)
    graph_version = models.CharField(max_length=10, default="v23.0")
    access_token_enc = models.TextField(blank=True)
    access_token_last4 = models.CharField(max_length=4, blank=True)
    app_secret_enc = models.TextField(blank=True)
    app_secret_last4 = models.CharField(max_length=4, blank=True)
    verify_token_enc = models.TextField(blank=True)
    verify_token_last4 = models.CharField(max_length=4, blank=True)
    test_recipients = models.TextField(blank=True)
    connection_status = models.CharField(max_length=12, default="unknown")
    display_phone_number = models.CharField(max_length=40, blank=True)
    verified_name = models.CharField(max_length=120, blank=True)
    quality_rating = models.CharField(max_length=20, blank=True)
    waba_name = models.CharField(max_length=120, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=500, blank=True)
    webhook_verified_at = models.DateTimeField(null=True, blank=True)
    last_webhook_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        base_manager_name = "all_orgs"
        constraints = [models.UniqueConstraint(fields=["organization", "workspace_key"], name="uniq_wacfg_workspace_per_org")]


class WhatsAppWebhookEvent(TenantModel):
    """Idempotency ledger. dedupe_key is unique, so a re-delivered webhook can never be processed twice.
    It also parks status updates that arrive before we know the outbound message id (applied=False)."""
    dedupe_key = models.CharField(max_length=200)
    kind = models.CharField(max_length=10)
    wamid = models.CharField(max_length=128, db_index=True)
    status_value = models.CharField(max_length=12, blank=True)
    event_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=20, blank=True)
    error_message = models.CharField(max_length=300, blank=True)
    applied = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        base_manager_name = "all_orgs"
        constraints = [models.UniqueConstraint(fields=["organization", "dedupe_key"], name="uniq_wawebhook_dedupe_per_org")]


class WhatsAppMessage(TenantModel):
    DIR_IN, DIR_OUT = "in", "out"
    RECEIVED, QUEUED, SENT, DELIVERED, READ, FAILED = "received", "queued", "sent", "delivered", "read", "failed"

    direction = models.CharField(max_length=3)
    wamid = models.CharField(max_length=128, unique=True, null=True, blank=True)
    wa_id = models.CharField(max_length=20, db_index=True)
    contact = models.ForeignKey("crm.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    message_type = models.CharField(max_length=30, default="text")
    body = models.TextField(blank=True)
    template_name = models.CharField(max_length=512, blank=True)
    template_language = models.CharField(max_length=12, blank=True)
    status = models.CharField(max_length=12, db_index=True)
    is_test = models.BooleanField(default=False)
    error_code = models.CharField(max_length=20, blank=True)
    error_message = models.CharField(max_length=300, blank=True)
    provider_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    failed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        base_manager_name = "all_orgs"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["direction", "created_at"], name="engage_wam_dir_created_idx"),
            models.Index(fields=["wa_id", "direction", "provider_at"], name="engage_wam_window_idx"),
        ]


class WhatsAppApiError(TenantModel):
    """Recent failed Meta API calls, sanitised (never contains a credential). Pruned to the latest 50."""
    operation = models.CharField(max_length=30)
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    code = models.CharField(max_length=20, blank=True)
    message = models.CharField(max_length=400)
    fbtrace_id = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        base_manager_name = "all_orgs"
        ordering = ["-created_at", "-id"]


class WhatsAppRawEvent(TenantModel):
    """Durable inbox for webhook requests that passed signature verification. Stored BEFORE any processing so that neither
    Growwex's own processing nor a forwarding receiver can cause an event to be lost. The raw bytes are kept only so they
    can be forwarded byte-identically (signature intact) and re-processed; they are pruned after a retention period."""
    body = models.BinaryField()
    body_sha256 = models.CharField(max_length=64)
    signature_256 = models.CharField(max_length=100, blank=True)
    signature_sha1 = models.CharField(max_length=100, blank=True)
    content_type = models.CharField(max_length=100, blank=True)
    user_agent = models.CharField(max_length=200, blank=True)
    received_at = models.DateTimeField(auto_now_add=True, db_index=True)
    arrived_forwarded = models.BooleanField(default=False)
    local_status = models.CharField(max_length=10, default="pending")
    local_attempts = models.PositiveSmallIntegerField(default=0)
    local_error = models.CharField(max_length=300, blank=True)
    local_done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        base_manager_name = "all_orgs"
        constraints = [models.UniqueConstraint(fields=["organization", "body_sha256"], name="uniq_waraw_sha_per_org")]


class WhatsAppForwardDelivery(TenantModel):
    """Outbox row: one per (event, target). status: pending | delivered | unconfirmed | failed."""
    event = models.ForeignKey(WhatsAppRawEvent, on_delete=models.CASCADE, related_name="deliveries")
    target = models.CharField(max_length=20)
    status = models.CharField(max_length=12, default="pending")
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    last_http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    last_error = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        base_manager_name = "all_orgs"
        constraints = [models.UniqueConstraint(fields=["event", "target"], name="engage_wfd_event_target_uniq")]
        indexes = [models.Index(fields=["status", "next_attempt_at"], name="engage_wfd_due_idx")]
