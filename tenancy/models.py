from decimal import Decimal
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
import secrets

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q
from django.utils import timezone

from .managers import TenantManager, UnscopedManager

STATUS_ACTIVE, STATUS_SUSPENDED, STATUS_ARCHIVED = "active", "suspended", "archived"
ORG_STATUSES = [(STATUS_ACTIVE, "Active"), (STATUS_SUSPENDED, "Suspended"), (STATUS_ARCHIVED, "Archived")]

ORG_ROLE_ADMIN, ORG_ROLE_MEMBER = "admin", "member"
ORG_ROLES = [(ORG_ROLE_ADMIN, "Organisation admin"), (ORG_ROLE_MEMBER, "Member")]

_prefix_validator = RegexValidator(r"^[A-Z]{2,5}$", "Lead ID prefix must be 2-5 capital letters.")


def new_org_code():
    return "ORG-" + secrets.token_hex(4).upper()


def org_logo_path(instance, filename):
    """New logos go under org-logos/<org slug>/<random>.<ext>: a per-tenant prefix, never the client's file name. Existing logos keep
    their stored name (org_logos/...), so nothing already uploaded moves or breaks."""
    import os
    import uuid
    ext = os.path.splitext(filename)[1].lower()[:6]
    return f"org-logos/{instance.slug or 'new'}/{uuid.uuid4().hex}{ext}"


def logo_storage():
    from .storage import logo_storage as _factory
    return _factory()


class Organization(models.Model):
    """One customer company. Platform-global table (it is the tenant root, so it has no organization FK)."""

    name = models.CharField(max_length=160)
    org_code = models.CharField("Organisation ID", max_length=20, unique=True, default=new_org_code, editable=False)
    slug = models.SlugField(max_length=80, unique=True)
    lead_prefix = models.CharField(max_length=5, unique=True, validators=[_prefix_validator],
                                   help_text="Prefix of every Lead ID (KM-1058). Unique across the platform and locked after creation.")
    status = models.CharField(max_length=12, choices=ORG_STATUSES, default=STATUS_ACTIVE, db_index=True)
    logo = models.ImageField(upload_to=org_logo_path, storage=logo_storage, blank=True)   # private; served only through an org-checked view
    contact_person = models.CharField(max_length=120, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)
    industry = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    archived_at = models.DateTimeField(null=True, blank=True)
    suspended_reason = models.CharField(max_length=240, blank=True)
    onboarding_email_sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def is_usable(self):
        return self.status == STATUS_ACTIVE

    def clean(self):
        super().clean()
        if self.lead_prefix:
            self.lead_prefix = self.lead_prefix.upper()


class OrganizationMembership(models.Model):
    """Membership decides which organisation a user belongs to. v1 rule: one ACTIVE membership per user."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="org_memberships")
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="memberships")
    org_role = models.CharField(max_length=10, choices=ORG_ROLES, default=ORG_ROLE_MEMBER)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "organization"], name="uniq_membership_user_org"),
            models.UniqueConstraint(fields=["user"], condition=Q(is_active=True), name="uniq_active_membership_per_user"),
        ]
        indexes = [models.Index(fields=["organization", "is_active"], name="tn_mem_org_active_idx")]

    def __str__(self):
        return f"{self.user_id}@{self.organization_id} ({self.org_role})"


class PlatformOwner(models.Model):
    """The exclusive platform Super Admin. A separate table, NOT auth.is_superuser: ``is_superuser`` keeps meaning
    'top admin inside the one organisation' and never grants cross-organisation power."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="platform_owner")
    created_at = models.DateTimeField(default=timezone.now)
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return f"PlatformOwner({self.user_id})"


# --- packages and subscriptions ---------------------------------------------------------------------------------------
PRODUCT_CRM, PRODUCT_ERP, PRODUCT_ENGAGE = "crm", "erp", "engage"
PRODUCTS = [(PRODUCT_CRM, "CRM"), (PRODUCT_ERP, "ERP"), (PRODUCT_ENGAGE, "Engage AI")]


class Package(models.Model):
    """A sellable bundle (CRM, ERP, Engage AI, or a combination). Platform-global."""

    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    products = models.JSONField(default=list, help_text="Subset of: crm, erp, engage")
    default_user_limit = models.PositiveIntegerField(default=5)
    module_permissions = models.JSONField(default=list, blank=True, help_text="Module keys unlocked by this package")
    description = models.CharField(max_length=240, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def clean(self):
        valid = {p for p, _ in PRODUCTS}
        bad = [p for p in (self.products or []) if p not in valid]
        if bad:
            raise ValidationError({"products": f"Unknown product(s): {', '.join(bad)}"})


SUB_ACTIVE, SUB_TRIAL, SUB_EXPIRED, SUB_CANCELLED = "active", "trial", "expired", "cancelled"
SUB_STATUSES = [(SUB_ACTIVE, "Active"), (SUB_TRIAL, "Trial"), (SUB_EXPIRED, "Expired"), (SUB_CANCELLED, "Cancelled")]


class OrganizationSubscription(models.Model):
    """Organisation -> package assignment. No payment data lives here (Razorpay is a separate phase)."""

    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="subscriptions")
    package = models.ForeignKey(Package, on_delete=models.PROTECT, related_name="subscriptions")
    status = models.CharField(max_length=10, choices=SUB_STATUSES, default=SUB_ACTIVE, db_index=True)
    start_date = models.DateField(default=timezone.localdate)
    expiry_date = models.DateField(null=True, blank=True)
    user_limit = models.PositiveIntegerField(default=5)
    extra_modules = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-start_date", "-id"]
        indexes = [models.Index(fields=["organization", "status"], name="tn_sub_org_status_idx")]

    def __str__(self):
        return f"{self.organization_id}:{self.package_id}:{self.status}"

    @property
    def is_current(self):
        today = timezone.localdate()
        if self.status not in (SUB_ACTIVE, SUB_TRIAL):
            return False
        if self.start_date and self.start_date > today:
            return False
        return not (self.expiry_date and self.expiry_date < today)


class OrganizationApiKey(models.Model):
    """Per-organisation integration key (leads API, n8n pull/ack). Only the SHA-256 hash is stored."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="api_keys")
    purpose = models.CharField(max_length=30, default="leads")
    key_hash = models.CharField(max_length=64, unique=True)
    prefix = models.CharField(max_length=10)
    created_at = models.DateTimeField(default=timezone.now)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["organization", "purpose"], name="tn_key_org_purpose_idx")]


def new_mfa_generation():
    """Random per-row, so a re-created factor can never match the generation stamped into an older session."""
    import secrets
    return secrets.randbelow(2**31 - 2) + 1


class PlatformOwnerMFA(models.Model):
    """TOTP authenticator-app second factor for a Platform Owner. The shared secret must be readable to verify codes, so it is
    stored ENCRYPTED (Fernet, tenancy/mfa.py); it is never logged and is shown only once, during enrolment.
    ``generation`` is stamped into the session at verification: bumping it (reset, disable, re-enrolment) invalidates every
    existing session of that owner at once. ``last_used_step`` is the TOTP time-step last accepted (replay protection)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="owner_mfa")
    secret_enc = models.TextField()
    is_enabled = models.BooleanField(default=False)           # False while enrolment is pending confirmation
    generation = models.PositiveIntegerField(default=new_mfa_generation)
    last_used_step = models.BigIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    confirmed_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"OwnerMFA({self.user_id}, enabled={self.is_enabled})"


class PlatformOwnerRecoveryCode(models.Model):
    """One-time recovery code. Only a salted hash is stored (never the code); ``used_at`` makes it single-use."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="owner_recovery_codes")
    code_hash = models.CharField(max_length=256)
    created_at = models.DateTimeField(default=timezone.now)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["user", "used_at"], name="tn_rc_user_used_idx")]


class AuthThrottle(models.Model):
    """Failure counters and temporary lockouts for sign-in and MFA attempts (tenancy/throttle.py). Database-backed so the limits
    hold across web instances and restarts. ``key_hash`` is a keyed hash of the identifier (username / IP / user id): neither
    names nor addresses are stored. Lockouts always expire; nothing here ever blocks an account permanently."""

    scope = models.CharField(max_length=24)
    key_hash = models.CharField(max_length=64)
    fail_count = models.PositiveIntegerField(default=0)
    window_started = models.DateTimeField(default=timezone.now)
    lock_level = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["scope", "key_hash"], name="tn_throttle_scope_key_uniq")]
        indexes = [models.Index(fields=["updated_at"], name="tn_throttle_updated_idx")]


class PlatformAuditLog(models.Model):
    """Append-only audit of platform-level actions (org create/suspend/archive, workspace switching, ...)."""

    at = models.DateTimeField(default=timezone.now, db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=60, db_index=True)
    organization = models.ForeignKey(Organization, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    detail = models.TextField(blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)

    class Meta:
        ordering = ["-at", "-id"]


class PlatformSetting(models.Model):
    """Platform-wide settings owned by the Platform Owner (global; NOT per organisation)."""

    key = models.CharField(max_length=60, unique=True)
    value = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.key


PLATFORM_SETTING_DEFAULTS = {
    "default_package": ("crm", "Package pre-selected when creating an organisation"),
    "default_trial_days": ("14", "Default subscription length (days) offered by the creation wizard"),
    "send_onboarding_email": ("1", "Send the onboarding e-mail to a new organisation admin when e-mail is configured (1/0)"),
    "platform_support_email": ("", "Support address shown in onboarding e-mails"),
    # Platform Owner session policy. Blank = use the environment default (see tenancy/security.py); values are clamped to safe ranges.
    "owner_idle_timeout_minutes": ("", "Platform Owner idle session timeout in minutes (5-120; blank = environment default)"),
    "owner_session_max_hours": ("", "Platform Owner absolute session lifetime in hours (1-24; blank = environment default)"),
    "owner_reauth_minutes": ("", "Minutes a fresh password + authenticator confirmation stays valid for sensitive actions (1-60; blank = environment default)"),
}


def get_platform_setting(key):
    row = PlatformSetting.objects.filter(key=key).first()
    return row.value if row is not None else PLATFORM_SETTING_DEFAULTS.get(key, ("", ""))[0]


class DemoRequest(models.Model):
    """Public "Request a Demo" lead for Growwex itself (platform-global, no tenant)."""
    STATUSES = [("pending", "Pending"), ("approved", "Approved"), ("rejected", "Rejected")]
    full_name = models.CharField(max_length=120)
    company = models.CharField("Business / company name", max_length=160)
    email = models.EmailField()
    mobile = models.CharField("Mobile number", max_length=15)
    city = models.CharField(max_length=80)
    category = models.CharField("Business category", max_length=80)
    employees = models.PositiveIntegerField("Number of employees")
    monthly_leads = models.PositiveIntegerField("Approximate monthly leads")
    requirements = models.TextField("CRM requirements", max_length=2000)
    message = models.TextField("Additional message", max_length=2000, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default="pending", db_index=True)
    reason = models.CharField(max_length=240, blank=True)
    organization = models.OneToOneField(Organization, null=True, blank=True, on_delete=models.PROTECT, related_name="demo_request")
    ip = models.CharField(max_length=45, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["email"], condition=Q(status="pending"), name="uniq_pending_demo_email")]

    @property
    def ref(self):
        return f"DR-{self.pk:05d}"


LEDGER_KINDS = [("income", "Money received"), ("refund", "Refund paid"), ("expense", "Expense paid"), ("opening", "Opening cash + bank balance (start of day)")]
LEDGER_CATEGORIES = [(c, c) for c in ("Subscription - new", "Subscription - renewal", "Other income", "Hosting and server", "Database",
    "Domain and infrastructure", "AI API", "Marketing", "Employees and operations", "Software", "Payment gateway charges",
    "Legal and compliance", "Tax payment", "Other", "Opening balance")]


class LedgerEntry(models.Model):
    """Growwex's OWN books (cash basis). Never holds customer organisations' business turnover. Reversed, never deleted."""
    kind = models.CharField("Type", max_length=8, choices=LEDGER_KINDS)
    category = models.CharField(max_length=40, choices=LEDGER_CATEGORIES)
    date = models.DateField("Payment date", default=timezone.localdate)
    amount = models.DecimalField("Amount incl. GST (INR)", max_digits=14, decimal_places=2)
    gst = models.DecimalField("GST included", max_digits=14, decimal_places=2, default=0)
    fee = models.DecimalField("Gateway fee deducted (incl. its GST)", max_digits=14, decimal_places=2, default=0)
    party = models.CharField("Customer / vendor", max_length=160, blank=True)
    method = models.CharField("Payment method", max_length=40, blank=True)
    reference = models.CharField("Transaction reference", max_length=80, blank=True)
    note = models.CharField(max_length=240, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversal_reason = models.CharField(max_length=240, blank=True)

    class Meta:
        ordering = ["-date", "-pk"]
        constraints = [models.UniqueConstraint(fields=["kind", "reference"], condition=~Q(reference="") & Q(reversed_at__isnull=True),
                                               name="uniq_live_ledger_reference")]


class PlanPrice(models.Model):
    """One version of the commercial terms of a package. Terms are never edited: a change is a new row, the old one is archived."""
    package = models.ForeignKey(Package, on_delete=models.PROTECT, related_name="prices")
    name = models.CharField("Plan name", max_length=80)
    price = models.DecimalField("Price (INR)", max_digits=12, decimal_places=2, validators=[MinValueValidator(1)])
    months = models.PositiveSmallIntegerField("Paid validity (months)", default=12, validators=[MinValueValidator(1)])
    bonus_months = models.PositiveSmallIntegerField("Extra free months", default=0)
    renewal_price = models.DecimalField("Renewal price per year", max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    feature_request_fee = models.DecimalField("Extra feature request fee", max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-is_active", "price", "-pk"]


class Coupon(models.Model):
    code = models.CharField(max_length=30, unique=True)
    kind = models.CharField(max_length=7, choices=[("percent", "Percentage"), ("fixed", "Fixed ₹")])
    value = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    expires_on = models.DateField(null=True, blank=True)
    max_uses = models.PositiveIntegerField(default=1, validators=[MinValueValidator(1)])
    is_active = models.BooleanField(default=True)

    def clean(self):
        self.code = (self.code or "").strip().upper()
        if self.kind == "percent" and self.value and self.value > 100:
            raise ValidationError({"value": "A percentage cannot exceed 100."})


class CouponRedemption(models.Model):
    coupon = models.ForeignKey(Coupon, on_delete=models.PROTECT, related_name="redemptions")
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    price = models.ForeignKey("PlanPrice", on_delete=models.PROTECT)
    discount = models.DecimalField(max_digits=12, decimal_places=2)
    final_amount = models.DecimalField(max_digits=12, decimal_places=2)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-id"]
        constraints = [models.UniqueConstraint(fields=["coupon", "organization"], name="tn_coupon_once_per_org")]


class WebAuthnCredential(models.Model):
    """A passkey. Only the PUBLIC key is stored; biometrics never leave the user's device."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="passkeys")
    credential_id = models.CharField(max_length=1400, unique=True)      # base64url
    public_key = models.TextField()                                     # base64url COSE key
    sign_count = models.BigIntegerField(default=0)
    rp_id = models.CharField(max_length=253)
    name = models.CharField(max_length=60)
    device_type = models.CharField(max_length=20, blank=True)
    backed_up = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Passkey({self.user_id}, {self.name})"


class UserSession(models.Model):
    """One row per signed-in browser. ``sid`` lives in the session data, so it survives session-key rotation."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="login_sessions")
    sid = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=200, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)


# --- Growwex invoices (platform level: Growwex bills its own customers; never organisation-scoped) ------------------
class BillingProfile(models.Model):
    """Single row (pk=1): what is printed on invoices. Blank means "not configured": nothing is invented."""
    business_name = models.CharField(max_length=120, default="Growwex")
    address = models.CharField(max_length=300, blank=True)
    phone = models.CharField(max_length=40, blank=True, default="7877419225")
    email = models.EmailField(blank=True, default="growwex1@gmail.com")
    header_badge = models.CharField(max_length=30, blank=True, default="NEW YEAR 2027")
    number_prefix = models.CharField(max_length=10, default="GWX")
    bank_name = models.CharField(max_length=80, blank=True)
    account_holder = models.CharField(max_length=80, blank=True)
    account_number = models.CharField(max_length=34, blank=True)
    ifsc = models.CharField(max_length=15, blank=True)
    upi_id = models.CharField(max_length=80, blank=True)
    accepted_methods = models.CharField(max_length=200, blank=True, default="UPI \u00b7 Bank Transfer \u00b7 Razorpay \u00b7 Debit/Credit Card")
    payment_terms = models.TextField(blank=True, default="Payment is due on or before the due date shown above.\nPlease quote the invoice number with your payment.")
    terms = models.TextField(blank=True, default="Services are provided as per the agreed plan or quotation.\nWork outside the agreed scope is billed separately.")
    refund_policy = models.TextField(blank=True, default="As per the Growwex Refund & Cancellation Policy shared with the customer.")
    gst_registered = models.BooleanField(default=False)
    gstin = models.CharField(max_length=15, blank=True)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    updated_at = models.DateTimeField(auto_now=True)


class InvoiceSequence(models.Model):
    """Last number used per year. A number is never reused, even after an invoice is deleted."""
    year = models.PositiveIntegerField(unique=True)
    last = models.PositiveIntegerField(default=0)


class InvoiceCustomer(models.Model):
    name = models.CharField(max_length=160)
    contact_person = models.CharField(max_length=120, blank=True)
    address = models.CharField(max_length=300, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    organization = models.ForeignKey(Organization, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["name", "pk"]

    @property
    def code(self):
        return f"GWX-C{self.pk:04d}"

    def __str__(self):
        return f"{self.name} ({self.code})"


class Invoice(models.Model):
    TYPES = [("new", "New subscription"), ("renewal", "Renewal"), ("upgrade", "Plan upgrade"), ("service", "Services"), ("other", "Other")]
    number = models.CharField(max_length=30, unique=True)
    customer = models.ForeignKey(InvoiceCustomer, on_delete=models.PROTECT, related_name="invoices")
    invoice_type = models.CharField(max_length=10, choices=TYPES, default="new")
    issue_date = models.DateField(default=timezone.localdate, db_index=True)
    due_date = models.DateField(db_index=True)
    # snapshots, so editing a customer or the business profile never rewrites an issued invoice
    bill_to = models.JSONField(default=dict)
    issuer = models.JSONField(default=dict)
    tax_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    discount_total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    amount_paid = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    notes = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-issue_date", "-pk"]

    @property
    def balance(self):
        return self.total - self.amount_paid

    @property
    def status(self):
        if self.cancelled_at:
            return "cancelled"
        if self.balance <= 0:
            return "paid"
        if self.due_date < timezone.localdate():
            return "overdue"
        return "partial" if self.amount_paid > 0 else "unpaid"

    @property
    def status_label(self):
        return {"cancelled": "Cancelled", "paid": "Paid", "overdue": "Overdue", "partial": "Partially paid", "unpaid": "Unpaid"}[self.status]


class InvoiceItem(models.Model):
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    description = models.CharField(max_length=200)
    plan = models.CharField(max_length=60, blank=True)
    duration = models.CharField(max_length=60, blank=True)
    quantity = models.DecimalField(max_digits=10, decimal_places=2, default=1)
    unit_price = models.DecimalField(max_digits=12, decimal_places=2)
    discount = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        ordering = ["pk"]

    @property
    def amount(self):
        from decimal import ROUND_HALF_UP, Decimal
        return (self.quantity * self.unit_price).quantize(Decimal("0.01"), ROUND_HALF_UP) - self.discount


class InvoicePayment(models.Model):
    """A receipt. Never edited or deleted: a wrong one is reversed, which keeps the history."""
    METHODS = [("upi", "UPI"), ("bank", "Bank transfer"), ("razorpay", "Razorpay"), ("card", "Card"), ("cash", "Cash"), ("other", "Other")]
    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    paid_on = models.DateField(default=timezone.localdate)
    method = models.CharField(max_length=10, choices=METHODS)
    reference = models.CharField(max_length=80, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    recorded_at = models.DateTimeField(default=timezone.now)
    reversed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["pk"]

    @property
    def receipt_number(self):
        return f"RCPT-{self.pk:05d}"


class Invitation(models.Model):
    """An organisation admin invites one e-mail address to join that organisation as staff. Single use; hash only."""
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    email = models.EmailField()
    token_hash = models.CharField(max_length=64, unique=True)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    accepted_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-pk"]

    @property
    def state(self):
        if self.accepted_at:
            return "Accepted"
        if self.revoked_at:
            return "Revoked"
        return "Expired" if self.expires_at <= timezone.now() else "Pending"
