from django import forms
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone
from tenancy.access import org_users

from .datefmt import DateTextField
from . import holidays as holiday_rules
from . import followups
from . import requirements as requirement_catalog
from .models import Contact, Holiday, Lead, Segment, StaffProfile

TEXT_WIDGET = {"class": "field-input"}


def _email_taken(email, exclude_pk=None):
    """
    True if another account already uses this address as its email OR as its login username.
    Accounts log in with ``username`` and the CRM stores the email there, so a clash on either column
    would let one account shadow another at sign-in (or crash on the unique username constraint).
    """
    qs = User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email))
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    return qs.exists()


def sync_username_with_email(user, old_email, new_email):
    """
    Keep an email-style login in step with the email. Only accounts whose username currently equals
    their OLD email are touched (usernames such as a superuser's "admin" are left alone), so the
    account the person signs in with always matches the email shown in the CRM. The caller saves.
    """
    if old_email and new_email and user.username.lower() == old_email.lower():
        user.username = new_email


class RegisterForm(UserCreationForm):
    """
    Public self-registration. Always creates a STAFF account —
    role promotion to admin only happens through Staff Management,
    never through this form.
    """

    full_name = forms.CharField(max_length=150, widget=forms.TextInput(attrs=TEXT_WIDGET))
    email = forms.EmailField(widget=forms.EmailInput(attrs=TEXT_WIDGET))
    phone = forms.CharField(max_length=20, required=False, widget=forms.TextInput(attrs=TEXT_WIDGET))
    reference_code = forms.CharField(max_length=50, required=False, widget=forms.TextInput(attrs=TEXT_WIDGET))

    class Meta:
        model = User
        fields = ["full_name", "email", "phone", "reference_code", "password1", "password2"]

    def clean_email(self):
        email = self.cleaned_data["email"]
        if _email_taken(email):
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        full_name = self.cleaned_data["full_name"].strip()
        first, _, last = full_name.partition(" ")
        user.first_name = first
        user.last_name = last
        user.email = self.cleaned_data["email"]
        user.username = self.cleaned_data["email"]  # login by email
        if commit:
            user.save()
            # The post_save signal already created a StaffProfile (role=staff
            # by default) — just fill in the extra fields the form collected.
            profile = user.staff_profile
            profile.phone = self.cleaned_data.get("phone", "")
            profile.reference_code = self.cleaned_data.get("reference_code", "")
            profile.role = StaffProfile.ROLE_STAFF
            profile.save()
        return user

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["password1"].widget.attrs.update(TEXT_WIDGET)
        self.fields["password2"].widget.attrs.update(TEXT_WIDGET)


class EmailAuthenticationForm(AuthenticationForm):
    """Standard AuthenticationForm, restyled to match the CRM's inputs."""

    remember_me = forms.BooleanField(required=False, initial=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update(TEXT_WIDGET)
        self.fields["username"].label = "Email / Username"
        self.fields["username"].widget.attrs.update(
            {"autocomplete": "username", "autocapitalize": "none", "spellcheck": "false", "placeholder": "you@company.com"}
        )
        self.fields["password"].widget.attrs.update(TEXT_WIDGET)
        self.fields["password"].widget.attrs.update({"autocomplete": "current-password", "placeholder": "Enter your password"})

    def get_invalid_login_error(self):
        """ONE message for a wrong password, an unknown account and an inactive account (no account enumeration). While the address or
        identifier is temporarily locked the message says so, identically for existing and non-existing accounts."""
        wait = getattr(self.request, "_auth_throttle_wait", 0) if self.request is not None else 0
        if wait:
            from tenancy.throttle import lock_message
            return forms.ValidationError(lock_message(wait), code="throttled")
        return super().get_invalid_login_error()

    def full_clean(self):
        super().full_clean()
        # Expose a failed sign-in to assistive tech: flag the inputs and point them at the visible error text.
        # (Only attributes change; no validation or authentication logic is touched.)
        if not self.is_bound:
            return
        for name, error_id in (("username", "login-username-error"), ("password", "login-password-error")):
            attrs = self.fields[name].widget.attrs
            if self.errors.get(name):
                attrs["aria-invalid"] = "true"
                attrs["aria-describedby"] = error_id
            elif self.non_field_errors():
                attrs["aria-invalid"] = "true"
                attrs["aria-describedby"] = "login-form-error"


class ProfileForm(forms.Form):
    """
    Self-service profile edit. Deliberately has no role field —
    staff (and admins editing themselves here) cannot self-promote.
    """

    full_name = forms.CharField(max_length=150, widget=forms.TextInput(attrs=TEXT_WIDGET))
    email = forms.EmailField(widget=forms.EmailInput(attrs=TEXT_WIDGET))
    phone = forms.CharField(max_length=20, required=False, widget=forms.TextInput(attrs=TEXT_WIDGET))

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)
        if user and not self.is_bound:
            self.fields["full_name"].initial = user.get_full_name()
            self.fields["email"].initial = user.email
            self.fields["phone"].initial = getattr(user, "staff_profile", None) and user.staff_profile.phone

    def clean_email(self):
        email = self.cleaned_data["email"]
        if _email_taken(email, exclude_pk=self.user.pk if self.user else None):
            raise forms.ValidationError("Another account already uses this email.")
        return email

    def save(self):
        full_name = self.cleaned_data["full_name"].strip()
        first, _, last = full_name.partition(" ")
        self.user.first_name = first
        self.user.last_name = last
        new_email = self.cleaned_data["email"]
        sync_username_with_email(self.user, self.user.email, new_email)
        self.user.email = new_email
        self.user.save()
        profile = self.user.staff_profile
        profile.phone = self.cleaned_data.get("phone", "")
        profile.save()
        return self.user


def _role_field(actor, current=None):
    """
    The Role dropdown for the staff forms. Lists ONLY roles ``actor`` may hand out (never more powerful than their own,
    Super Admin only for a Super Admin), plus the account's current role so an unchanged save always validates.
    Without the 'Assign roles' permission the field is shown disabled and fixed (new accounts get Sales Executive;
    edits keep the current role), so a crafted POST can't change it either (disabled fields ignore posted data).
    Returns (field, can_assign).
    """
    from . import permissions as catalog, rbac

    can_assign = actor is not None and bool(rbac.assignable_roles(actor))
    roles = rbac.assignable_roles(actor) if actor is not None else []
    if current is not None and all(r.pk != current.pk for r in roles):
        roles = roles + [current]
    if not can_assign:
        fixed = current or rbac.role_for_choice(catalog.LEGACY_STAFF_KEY)
        roles = [fixed] if fixed else []
    system = [(r.key, r.name) for r in roles if r.is_system]
    custom = [(r.key, r.name) for r in roles if not r.is_system]
    choices = (([("Standard roles", system)] if system else []) + ([("Custom roles", custom)] if custom else []))
    field = forms.ChoiceField(choices=choices, widget=forms.Select(attrs=TEXT_WIDGET), disabled=not can_assign,
                              help_text="" if can_assign else "You don't have permission to change roles.")
    if not can_assign and roles:
        field.initial = roles[0].key
    return field, can_assign


def _legacy_role_value(data):
    """Old clients / tests post role=staff: that is the Sales Executive role."""
    if data is not None and data.get("role") == "staff":
        data = data.copy()
        data["role"] = "sales_executive"
    return data


class StaffCreateForm(forms.Form):
    """Create a brand-new staff account with a role (limited to roles the creator may hand out)."""

    full_name = forms.CharField(max_length=150, widget=forms.TextInput(attrs=TEXT_WIDGET))
    email = forms.EmailField(widget=forms.EmailInput(attrs=TEXT_WIDGET))
    phone = forms.CharField(max_length=20, required=False, widget=forms.TextInput(attrs=TEXT_WIDGET))
    password = forms.CharField(widget=forms.PasswordInput(attrs=TEXT_WIDGET))
    status = forms.ChoiceField(choices=StaffProfile.STATUS_CHOICES, widget=forms.Select(attrs=TEXT_WIDGET))

    def __init__(self, data=None, *args, actor=None, **kwargs):
        super().__init__(_legacy_role_value(data), *args, **kwargs)
        self.actor = actor
        self.fields["role"], self.can_assign_role = _role_field(actor)
        self.order_fields(["full_name", "email", "phone", "password", "role", "status"])

    def clean_email(self):
        email = self.cleaned_data["email"]
        if _email_taken(email):
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_role(self):
        from . import permissions as catalog, rbac, super_admin_guard as guard

        role = rbac.role_for_choice(self.cleaned_data["role"])
        if role is not None and role.key == catalog.SUPER_ADMIN and guard.exclusive_enabled():
            raise forms.ValidationError(guard.MESSAGE)
        if role is None or (self.actor is None) or not (
                rbac.can_assign_role(self.actor, role) or (not self.can_assign_role and role.key == "sales_executive")):
            raise forms.ValidationError("You can't give that role.")
        return role

    def clean(self):
        """Run the project's AUTH_PASSWORD_VALIDATORS, exactly as self-registration does; enforce the plan's user limit."""
        cleaned = super().clean()
        from tenancy.context import get_current_org_id
        from tenancy.packages import can_add_user, user_limit

        org_id = get_current_org_id()
        if org_id is not None and not can_add_user(org_id):
            raise forms.ValidationError(
                f"Your plan allows {user_limit(org_id)} user(s) and all of them are in use. Ask the platform owner to raise the limit.")
        password = cleaned.get("password")
        if password:
            first, _, last = (cleaned.get("full_name") or "").strip().partition(" ")
            candidate = User(username=cleaned.get("email", ""), email=cleaned.get("email", ""),
                             first_name=first, last_name=last)
            try:
                validate_password(password, user=candidate)
            except ValidationError as exc:
                self.add_error("password", exc)
        return cleaned

    def save(self):
        from . import rbac

        full_name = self.cleaned_data["full_name"].strip()
        first, _, last = full_name.partition(" ")
        user = User.objects.create_user(
            username=self.cleaned_data["email"],
            email=self.cleaned_data["email"],
            password=self.cleaned_data["password"],
            first_name=first,
            last_name=last,
        )
        profile = user.staff_profile
        profile.phone = self.cleaned_data.get("phone", "")
        profile.status = self.cleaned_data["status"]
        profile.save()
        rbac.apply_role(user, self.cleaned_data["role"])  # sets crm_role + the admin/staff flag (+ superuser for Super Admin)
        return user


class StaffEditForm(forms.Form):
    """Edit an existing staff member's role / status / contact info."""

    full_name = forms.CharField(max_length=150, widget=forms.TextInput(attrs=TEXT_WIDGET))
    email = forms.EmailField(widget=forms.EmailInput(attrs=TEXT_WIDGET))
    phone = forms.CharField(max_length=20, required=False, widget=forms.TextInput(attrs=TEXT_WIDGET))
    status = forms.ChoiceField(choices=StaffProfile.STATUS_CHOICES, widget=forms.Select(attrs=TEXT_WIDGET))

    def __init__(self, data=None, *args, instance=None, actor=None, **kwargs):
        from . import rbac

        super().__init__(_legacy_role_value(data), *args, **kwargs)
        self.instance = instance
        self.actor = actor
        profile = instance.staff_profile
        self.current_role = rbac.resolve_role(profile) or (
            rbac.role_for_choice("admin" if profile.role == StaffProfile.ROLE_ADMIN else "sales_executive"))
        if instance.is_superuser:
            self.current_role = rbac.role_for_choice("super_admin") or self.current_role
        self.fields["role"], self.can_assign_role = _role_field(actor, self.current_role)
        from . import super_admin_guard as guard

        if guard.exclusive_enabled() and instance.is_superuser and self.current_role is not None:
            # The owner's role is fixed: shown, never editable (a disabled field ignores posted data), so it cannot be changed by accident.
            field = self.fields["role"]
            field.choices = [(self.current_role.key, self.current_role.name)]
            field.initial = self.current_role.key
            field.disabled = True
            field.help_text = "The Super Admin role cannot be changed here."
        self.order_fields(["full_name", "email", "phone", "role", "status"])
        if not self.is_bound:
            self.fields["full_name"].initial = instance.get_full_name()
            self.fields["email"].initial = instance.email
            self.fields["phone"].initial = profile.phone
            self.fields["status"].initial = profile.status
            if self.current_role:
                self.fields["role"].initial = self.current_role.key

    def clean_email(self):
        email = self.cleaned_data["email"]
        if _email_taken(email, exclude_pk=self.instance.pk):
            raise forms.ValidationError("Another account already uses this email.")
        return email

    def clean_role(self):
        from . import rbac

        role = rbac.role_for_choice(self.cleaned_data["role"])
        if role is None:
            raise forms.ValidationError("Choose a role.")
        from . import permissions as catalog, super_admin_guard as guard

        unchanged = self.current_role is not None and role.pk == self.current_role.pk
        if guard.exclusive_enabled() and ((role.key == catalog.SUPER_ADMIN and not unchanged)
                                          or (self.instance.is_superuser and role.key != catalog.SUPER_ADMIN)):
            raise forms.ValidationError(guard.MESSAGE)
        if not unchanged and (self.actor is None or not rbac.can_assign_role(self.actor, role)):
            raise forms.ValidationError("You can't give that role.")
        return role

    def save(self):
        from . import rbac

        full_name = self.cleaned_data["full_name"].strip()
        first, _, last = full_name.partition(" ")
        self.instance.first_name = first
        self.instance.last_name = last
        new_email = self.cleaned_data["email"]
        email_changed = new_email.lower() != (self.instance.email or "").lower()
        sync_username_with_email(self.instance, self.instance.email, new_email)
        self.instance.email = new_email
        self.instance.save()
        profile = self.instance.staff_profile
        if email_changed:
            # A new address has not been proven yet: it cannot receive password-reset links until it is verified
            # (Staff > Login & e-mail), and links issued to the old address stop working.
            profile.email_verified, profile.email_verified_at = False, None
            from .models import AuthToken
            AuthToken.objects.filter(user=self.instance, used_at__isnull=True).update(used_at=timezone.now())
        profile.phone = self.cleaned_data.get("phone", "")
        profile.status = self.cleaned_data["status"]
        profile.save()
        role = self.cleaned_data["role"]
        if self.current_role is None or role.pk != self.current_role.pk or profile.crm_role_id is None:
            rbac.apply_role(self.instance, role)
        return self.instance


class LeadForm(forms.ModelForm):
    """
    The CRM's own native Lead Form — recreated field-for-field to match
    the original n8n "Leads Form" (order, field types, required rules):

      1. Date (DD/MM/YYYY)  — plain text input, NOT a date picker
      2. Full Name          — text input
      3. Contact No.        — text input
      4. Work Profile       — dropdown
      5. Income             — text input
      6. Requirement        — dropdown
      7. Loan Amount        — text input
      8. Bank Calling       — text input
      9. Status             — dropdown
      10. Reference by      — text input
      11. Assigned To       — text input

    NOTE on Work Profile / Requirement dropdown options: the reference n8n
    form (https://example.app.n8n.cloud/form/00000000-0000-0000-0000-000000000000)
    is private — robots.txt blocks automated access — and no option list
    for these two fields exists anywhere in this project (models.py,
    api.py, n8n_integration.py, templates, README, git history). Per the
    explicit instruction to never invent/guess dropdown options, these two
    stay as required free-text inputs until you paste/screenshot the real
    option list — then it's a one-line change each to forms.ChoiceField.
    Status already has a real, existing dropdown (unchanged below).

    "Reference by" / "Assigned To" here are the free-text fields the n8n
    form itself collects (e.g. "KotaMoney") — separate from the CRM's own
    internal reference_by/assigned_to staff ownership FKs, which the view
    sets automatically and are not part of this form. See Lead model docs.
    """

    form_date = DateTextField(label="Date")
    next_followup_date = DateTextField(label="Next follow-up date", required=False)
    # "Amount" (was "Loan Amount"): the database column is unchanged. Whether it is mandatory depends on the chosen
    # requirement (Requirement.amount_required), so the rule lives in clean(), not on the field.
    loan_amount = forms.DecimalField(
        label="Amount",
        min_value=0,
        required=False,
        widget=forms.TextInput(attrs={**TEXT_WIDGET, "inputmode": "decimal", "placeholder": "e.g. 250000"}),
        error_messages={"invalid": "Enter a valid amount."},
    )
    # Dynamic requirements (admin-configurable). The browser shows a searchable list and sends the chosen id here;
    # the SERVER re-resolves it (and every conditional answer) - nothing from the browser is trusted.
    requirement_ref = forms.CharField(required=False, widget=forms.HiddenInput())
    # Double-submit / duplicate protection (create only; see crm/lead_guard.py).
    create_token = forms.CharField(required=False, max_length=64, widget=forms.HiddenInput())
    confirm_duplicate = forms.BooleanField(required=False, label="Yes, create it anyway")

    class Meta:
        model = Lead
        fields = [
            "form_date",
            "customer_name",
            "contact_number",
            "work_profile",
            "income",
            "requirement",
            "loan_amount",
            "bank_calling",
            "status",
            "reference_by_name",
            "assigned_to_name",
            "email",
            "city",
            "source",
            "interest",
            "next_followup_date",
            "next_followup_time",
            "followup_notes",
        ]
        labels = {
            "next_followup_date": "Next follow-up date",
            "next_followup_time": "Next follow-up time",
            "followup_notes": "Follow-up notes",
            "source": "Lead source",
            "contact_number": "Contact No.",
            "bank_calling": "Calling On The Behalf Of",
            "reference_by_name": "Reference by",
            "assigned_to_name": "Assigned To",
        }
        widgets = {
            "customer_name": forms.TextInput(attrs=TEXT_WIDGET),
            "contact_number": forms.TextInput(attrs={**TEXT_WIDGET, "type": "tel", "inputmode": "tel"}),
            # See the class docstring: real option lists needed before these
            # two can safely become dropdowns without guessing values.
            "work_profile": forms.TextInput(attrs=TEXT_WIDGET),
            "income": forms.TextInput(attrs=TEXT_WIDGET),
            # Hidden: filled with the chosen requirement's NAME for display / legacy clients; the server overwrites it
            # from the resolved catalogue entry, so tampering with it changes nothing.
            "requirement": forms.HiddenInput(),
            "bank_calling": forms.TextInput(attrs={**TEXT_WIDGET, "autocomplete": "off", "placeholder": "e.g. HDFC Bank, Bajaj Finance, LIC"}),
            "status": forms.Select(attrs=TEXT_WIDGET),
            "reference_by_name": forms.TextInput(attrs=TEXT_WIDGET),
            "assigned_to_name": forms.TextInput(attrs={**TEXT_WIDGET, "autocomplete": "off", "spellcheck": "false"}),
            "email": forms.EmailInput(attrs=TEXT_WIDGET),
            "city": forms.TextInput(attrs=TEXT_WIDGET),
            "source": forms.TextInput(attrs=TEXT_WIDGET),
            "interest": forms.Select(attrs=TEXT_WIDGET),
            "next_followup_time": forms.TimeInput(format="%H:%M", attrs={**TEXT_WIDGET, "type": "time"}),
            "followup_notes": forms.Textarea(attrs={**TEXT_WIDGET, "rows": 2}),
        }

    def __init__(self, *args, is_admin=False, **kwargs):
        super().__init__(*args, **kwargs)
        # Admin-only: pick the CRM staff owner (the real, permission-driving assignee).
        self.fields["assigned_to_user"] = forms.ModelChoiceField(
            label="Assign to staff (CRM owner)", required=False,
            queryset=org_users().filter(staff_profile__status="active").order_by("first_name", "username"),
            widget=forms.Select(attrs=TEXT_WIDGET), empty_label="— Unassigned —",
        )
        self.is_admin_form = is_admin
        if not is_admin:
            del self.fields["assigned_to_user"]
        elif self.instance and self.instance.pk:
            self.fields["assigned_to_user"].initial = self.instance.assigned_to_id

        # The n8n form makes every single field mandatory. Several of these
        # Lead model fields carry blank=True (to stay lenient for the
        # separate n8n -> Django inbound API in crm/api.py), so a plain
        # ModelForm would otherwise mark them optional. Force them required
        # here so this form matches the n8n form's behavior exactly: Django
        # validation AND the HTML5 "required" attribute (added automatically
        # by Django for any field with required=True) both apply.
        always_required = [
            "form_date",
            "customer_name",
            "contact_number",
            "work_profile",
            "income",
            "status",
            "reference_by_name",
            "assigned_to_name",
        ]
        # requirement / loan_amount (Amount) / bank_calling (Calling On The Behalf Of) are validated in clean():
        # they depend on the chosen requirement.
        self.fields["requirement"].required = False
        self.requirement_obj = None
        self.dynamic_errors = {}
        self.extra_data = {}
        if self.instance and self.instance.pk and self.instance.requirement_ref_id:
            self.fields["requirement_ref"].initial = self.instance.requirement_ref_id
        for field_name in always_required:
            self.fields[field_name].required = True

    def save(self, commit=True):
        """
        Persist the lead AND derive ``followup_status`` from the follow-up fields on this form (it used to
        be left blank, so a follow-up typed into Add/Edit Lead never counted as pending anywhere).
        An unchanged date on an already-completed follow-up stays completed; only a changed date/time
        (an explicit new schedule) reopens it. Old values come from ``self.initial`` (the persisted row).
        """
        lead = super().save(commit=False)
        if self.requirement_obj is not None:
            lead.requirement_ref = self.requirement_obj
            lead.requirement_category = self.requirement_obj.category
            lead.requirement = self.requirement_obj.name
            lead.extra_data = self.extra_data
        persisted = bool(lead.pk)
        lead.followup_status = followups.schedule_status(
            lead.followup_status,
            self.initial.get("next_followup_date") if persisted else None,
            self.initial.get("next_followup_time") if persisted else None,
            lead.next_followup_date, lead.next_followup_time,
        )
        if commit:
            lead.save()
            self.save_m2m()
        return lead

    def clean_work_profile(self):
        value = self.cleaned_data["work_profile"].strip()
        if not value:
            raise forms.ValidationError("Work Profile is required.")
        return value

    def clean_income(self):
        value = self.cleaned_data["income"].strip()
        if not value:
            raise forms.ValidationError("Income is required.")
        return value

    def clean_bank_calling(self):
        return self.cleaned_data["bank_calling"].strip()

    def clean_reference_by_name(self):
        value = self.cleaned_data["reference_by_name"].strip()
        if not value:
            raise forms.ValidationError("Reference by is required.")
        return value

    def clean_assigned_to_name(self):
        value = self.cleaned_data["assigned_to_name"].strip()
        if not value:
            raise forms.ValidationError("Assigned To is required.")
        return value

    def clean_customer_name(self):
        name = self.cleaned_data["customer_name"].strip()
        if not name:
            raise forms.ValidationError("Customer name is required.")
        return name

    def clean_contact_number(self):
        contact = self.cleaned_data["contact_number"].strip()
        digits = "".join(ch for ch in contact if ch.isdigit())
        if len(digits) < 7:
            raise forms.ValidationError("Enter a valid contact number.")
        # Preserve exactly what was typed (including any leading zero /
        # formatting) — never coerce this into a number.
        return contact

    # ------------------------------------------------------------------ requirement-dependent rules
    def clean(self):
        cleaned = super().clean()
        current = self.instance.requirement_ref if (self.instance and self.instance.pk and self.instance.requirement_ref_id) else None
        ref = (cleaned.get("requirement_ref") or "").strip()
        text = " ".join((cleaned.get("requirement") or "").split())
        req, message = requirement_catalog.resolve_requirement(ref, text, current=current)
        legacy_keep = False
        if req is None and not message:
            old = " ".join((self.instance.requirement or "").split()) if (self.instance and self.instance.pk) else ""
            if old and not ref and text.lower() == old.lower() and current is None:
                legacy_keep = True      # an old lead whose free-text requirement predates the catalogue: leave it as it is
            else:
                message = "Choose a requirement from the list."
        if message:
            self.add_error("requirement_ref", message)
        self.requirement_obj = req
        self.legacy_requirement = legacy_keep
        if req is not None:
            cleaned["requirement"] = req.name

        amount_required = req.amount_required if req is not None else True
        calling_required = req.calling_required if req is not None else True
        if amount_required and cleaned.get("loan_amount") in (None, "") and "loan_amount" not in self.errors:
            self.add_error("loan_amount", "Amount is required.")
        if calling_required and not (cleaned.get("bank_calling") or "").strip() and "bank_calling" not in self.errors:
            self.add_error("bank_calling", "Calling On The Behalf Of is required.")

        if req is not None:
            same = current is not None and current.pk == req.pk
            existing = self.instance.extra_data if (self.instance and self.instance.pk) else None
            self.extra_data, self.dynamic_errors = requirement_catalog.clean_dynamic_values(
                req, self.data, existing=existing, keep_existing=same)
            if self.dynamic_errors:
                self.add_error(None, "Please check the highlighted requirement details below.")
        return cleaned


class TransferForm(forms.Form):
    to_user = forms.ModelChoiceField(
        queryset=User.objects.none(),      # set per instance from the CURRENT organisation (see __init__)
        widget=forms.Select(attrs=TEXT_WIDGET), label="Transfer to",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["to_user"].queryset = org_users().filter(staff_profile__status="active").order_by("first_name", "username")

    reason = forms.CharField(max_length=300, required=False, label="Reason (optional)",
                             widget=forms.TextInput(attrs={**TEXT_WIDGET, "placeholder": "e.g. Customer requested senior assistance"}))


class DocumentTypeForm(forms.ModelForm):
    class Meta:
        from .models import DocumentType as _DT
        model = _DT
        fields = ["name", "category", "is_required", "is_default", "is_active"]
        widgets = {"name": forms.TextInput(attrs=TEXT_WIDGET), "category": forms.TextInput(attrs=TEXT_WIDGET)}

    def clean_name(self):
        from .models import DocumentType
        name = self.cleaned_data["name"].strip()
        qs = DocumentType.objects.filter(name__iexact=name, is_archived=False)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("A document with this name already exists.")
        return name


class ImportUploadForm(forms.Form):
    file = forms.FileField(label="CSV or Excel file")
    source_label = forms.CharField(max_length=100, required=False, label="Source label (optional)",
                                   widget=forms.TextInput(attrs={**TEXT_WIDGET, "placeholder": "e.g. Facebook Ads Sept"}))


class SegmentForm(forms.ModelForm):
    class Meta:
        model = Segment
        fields = ["name", "description"]
        widgets = {
            "name": forms.TextInput(attrs={**TEXT_WIDGET, "placeholder": "e.g. Jaipur Leads"}),
            "description": forms.Textarea(attrs={**TEXT_WIDGET, "rows": 3, "placeholder": "Optional"}),
        }

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        qs = Segment.objects.filter(name__iexact=name)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("A segment with this name already exists.")
        return name


class ContactForm(forms.ModelForm):
    """
    Manual single-contact Add / Edit form. Reuses the existing Contact
    model fields exactly as the importer populates them — no new fields,
    no new model. Admin-only fields (assignment) are added dynamically by
    the view, since a plain staff member creating a contact always owns it.
    """

    class Meta:
        model = Contact
        fields = [
            "name", "phone", "email", "address", "city", "work_profile",
            "income", "requirement", "loan_amount", "source", "status", "notes",
        ]
        widgets = {
            "name": forms.TextInput(attrs={**TEXT_WIDGET, "placeholder": "Full name"}),
            "phone": forms.TextInput(attrs={**TEXT_WIDGET, "type": "tel", "inputmode": "tel", "placeholder": "e.g. 98765 43210"}),
            "email": forms.EmailInput(attrs=TEXT_WIDGET),
            "address": forms.TextInput(attrs=TEXT_WIDGET),
            "city": forms.TextInput(attrs=TEXT_WIDGET),
            "work_profile": forms.TextInput(attrs=TEXT_WIDGET),
            "income": forms.TextInput(attrs=TEXT_WIDGET),
            "requirement": forms.TextInput(attrs=TEXT_WIDGET),
            "loan_amount": forms.NumberInput(attrs={**TEXT_WIDGET, "inputmode": "decimal", "step": "0.01"}),
            "source": forms.TextInput(attrs={**TEXT_WIDGET, "placeholder": "e.g. Walk-in, Referral"}),
            "status": forms.Select(attrs=TEXT_WIDGET),
            "notes": forms.Textarea(attrs={**TEXT_WIDGET, "rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Never let this form create/edit a "converted" contact by hand —
        # that transition only happens through the real convert-to-lead flow.
        self.fields["status"].choices = [c for c in Contact.STATUS_CHOICES if c[0] != Contact.STATUS_CONVERTED]
        # An ALREADY-converted contact must stay converted when it is edited and saved. Its status is
        # not among the choices above, so without this the dropdown would silently fall back to "New"
        # on save. Show it, lock it (disabled fields ignore POSTed values).
        if self.instance is not None and self.instance.pk and self.instance.status == Contact.STATUS_CONVERTED:
            self.fields["status"].choices = Contact.STATUS_CHOICES
            self.fields["status"].disabled = True
        self.fields["name"].required = True
        self.fields["phone"].required = True

    def clean_phone(self):
        phone = self.cleaned_data.get("phone", "").strip()
        if not phone:
            raise forms.ValidationError("Enter a contact number.")
        # Checked for new or changed numbers only, so older imported records can still be edited.
        if (not self.instance.pk or "phone" in self.changed_data) and not 7 <= sum(c.isdigit() for c in phone) <= 15:
            raise forms.ValidationError("Enter a valid contact number.")
        return phone


class HolidayForm(forms.ModelForm):
    """
    Add / Edit a holiday. Admin-only (the views enforce that; this form only validates).

    "Holiday type" is a convenience that fills in the end date on the server, so it
    works without JavaScript: Single day -> end = start, One week -> start + 6 days,
    One month -> start .. same date next month - 1 day. "Date range" uses the typed end date.

    Rules:
      * end date before start date              -> error on the End date field
      * same-name holiday on overlapping dates  -> refused (almost certainly entered twice)
      * exactly the same dates as another row   -> refused (uniq_holiday_period constraint)
      * overlaps another ACTIVE holiday         -> warning; saved only once the admin confirms
        with "Save anyway" (`confirm_overlap`). `self.overlaps` lists the clashing holidays.
    """

    duration = forms.ChoiceField(
        label="Holiday type", choices=holiday_rules.DURATION_CHOICES, initial=holiday_rules.DURATION_CUSTOM,
        widget=forms.Select(attrs=TEXT_WIDGET),
    )
    start_date = DateTextField(label="From")
    end_date = DateTextField(required=False, label="To")
    confirm_overlap = forms.BooleanField(required=False)

    class Meta:
        model = Holiday
        fields = ["name", "start_date", "end_date", "reason", "is_active"]
        labels = {"name": "Holiday name", "reason": "Reason / note", "is_active": "Active"}
        widgets = {
            "name": forms.TextInput(attrs={**TEXT_WIDGET, "placeholder": "e.g. Diwali Holiday"}),
            "reason": forms.Textarea(attrs={**TEXT_WIDGET, "rows": 2, "placeholder": "Optional - shown to admins only"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.overlaps = []
        if self.instance.pk and not self.is_bound and self.instance.is_single_day:
            self.initial["duration"] = holiday_rules.DURATION_SINGLE

    def clean_name(self):
        return " ".join(self.cleaned_data["name"].split())

    def clean(self):
        cleaned = super().clean()
        start = cleaned.get("start_date")
        if start is None:
            return cleaned  # the field itself already reported the problem

        # 1. Work out the end date.
        kind = cleaned.get("duration") or holiday_rules.DURATION_CUSTOM
        end = holiday_rules.end_for_preset(kind, start)
        if end is not None:
            self.errors.pop("end_date", None)  # a preset ignores whatever was typed in the To box
        else:
            end = cleaned.get("end_date")
            if end is None:
                if "end_date" not in self.errors:
                    self.add_error("end_date", "Enter the last day of the holiday, or choose \u201cSingle day\u201d.")
                return cleaned
        cleaned["end_date"] = end

        # 2. Basic sanity.
        if end < start:
            self.add_error("end_date", "The end date cannot be before the start date.")
            return cleaned
        if (end - start).days + 1 > holiday_rules.MAX_SPAN_DAYS:
            self.add_error("end_date", f"A single holiday can span at most {holiday_rules.MAX_SPAN_DAYS} days. Check the dates, or split it into two.")
        if start.year < holiday_rules.MIN_YEAR or end.year > holiday_rules.MAX_YEAR:
            self.add_error("start_date", f"Enter a year between {holiday_rules.MIN_YEAR} and {holiday_rules.MAX_YEAR}.")
        if self.errors:
            return cleaned

        # 3. Accidental duplicates / overlaps.
        pk = self.instance.pk
        name = cleaned.get("name")
        if name:
            clash = holiday_rules.find_same_name_conflict(name, start, end, pk)
            # (identical dates are reported by the uniq_holiday_period constraint instead - don't say it twice)
            if clash and (clash.start_date, clash.end_date) != (start, end):
                raise forms.ValidationError(
                    f"A holiday named \u201c{clash.name}\u201d already covers {clash.start_date:%d/%m/%Y} - {clash.end_date:%d/%m/%Y}"
                    f"{'' if clash.is_active else ' (currently inactive)'}. Edit or re-activate that one instead of adding a duplicate."
                )
        if cleaned.get("is_active") and not cleaned.get("confirm_overlap"):
            overlaps = [h for h in holiday_rules.find_overlaps(start, end, pk) if (h.start_date, h.end_date) != (start, end)]
            if overlaps:
                self.overlaps = overlaps
                raise forms.ValidationError("These dates overlap another active holiday. Nothing has been saved yet.", code="overlap")
        return cleaned

