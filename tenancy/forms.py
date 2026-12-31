import re

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.utils.text import slugify

from .models import Organization, OrganizationSubscription, Package, PRODUCTS, SUB_STATUSES

User = get_user_model()
W = {"class": "pf-input"}


class OrganizationForm(forms.ModelForm):
    class Meta:
        model = Organization
        fields = ["name", "slug", "logo", "contact_person", "email", "phone", "address", "industry"]       # lead_prefix is locked after creation
        widgets = {"name": forms.TextInput(attrs=W), "slug": forms.TextInput(attrs=W), "lead_prefix": forms.TextInput(attrs={**W, "maxlength": 5}),
                   "contact_person": forms.TextInput(attrs=W), "email": forms.EmailInput(attrs=W), "phone": forms.TextInput(attrs=W),
                   "address": forms.Textarea(attrs={**W, "rows": 2}), "industry": forms.TextInput(attrs=W)}
        help_texts = {"slug": "Short unique handle (letters, numbers, dashes). Cannot be reused."}

    def clean_slug(self):
        slug = slugify(self.cleaned_data["slug"])
        if not slug:
            raise forms.ValidationError("Enter a valid slug.")
        return slug

    def clean_logo(self):
        f = self.cleaned_data.get("logo")
        if f and hasattr(f, "size"):
            if f.size > 1024 * 1024:
                raise forms.ValidationError("Logo must be under 1 MB.")
            if getattr(f, "content_type", "") not in ("image/png", "image/jpeg", "image/webp"):
                raise forms.ValidationError("Logo must be a PNG, JPEG or WebP image.")
        return f


class WizardForm(forms.Form):
    """All four wizard steps, validated together on the server (the page shows them one step at a time)."""

    # 1. organisation
    name = forms.CharField(max_length=160, widget=forms.TextInput(attrs=W))
    slug = forms.CharField(max_length=80, required=False, widget=forms.TextInput(attrs=W), help_text="Leave blank to derive from the name.")
    lead_prefix = forms.CharField(max_length=5, widget=forms.TextInput(attrs={**W, "maxlength": 5}),
                                  help_text="2-5 capital letters before every Lead ID (e.g. KM-1058). Unique and locked after creation.")
    contact_person = forms.CharField(max_length=120, required=False, widget=forms.TextInput(attrs=W))
    email = forms.EmailField(required=False, widget=forms.EmailInput(attrs=W))
    phone = forms.CharField(max_length=30, required=False, widget=forms.TextInput(attrs=W))
    address = forms.CharField(required=False, widget=forms.Textarea(attrs={**W, "rows": 2}))
    industry = forms.CharField(max_length=80, required=False, widget=forms.TextInput(attrs=W))
    # 2. first organisation admin
    admin_username = forms.CharField(max_length=150, widget=forms.TextInput(attrs=W))
    admin_email = forms.EmailField(widget=forms.EmailInput(attrs=W))
    admin_first_name = forms.CharField(max_length=60, widget=forms.TextInput(attrs=W))
    admin_last_name = forms.CharField(max_length=60, required=False, widget=forms.TextInput(attrs=W))
    # 3. package and subscription
    package = forms.ModelChoiceField(queryset=Package.objects.none(), widget=forms.Select(attrs=W))
    sub_status = forms.ChoiceField(choices=SUB_STATUSES, initial="active", widget=forms.Select(attrs=W))
    start_date = forms.DateField(initial=timezone.localdate, widget=forms.DateInput(attrs={**W, "type": "date"}))
    duration_days = forms.IntegerField(min_value=1, max_value=3650, initial=365, widget=forms.NumberInput(attrs=W),
                                       help_text="Subscription length in days; the expiry date is calculated from the start date.")
    user_limit = forms.IntegerField(min_value=1, max_value=100000, initial=5, widget=forms.NumberInput(attrs=W))
    # 4. integrations / settings
    company_name = forms.CharField(max_length=160, required=False, widget=forms.TextInput(attrs=W),
                                   help_text="Shown inside the CRM. Defaults to the organisation name.")
    generate_api_key = forms.BooleanField(required=False, initial=True, label="Generate a leads / n8n API key for this organisation")
    send_onboarding_email = forms.BooleanField(required=False, initial=True, label="E-mail the admin their sign-in details (if e-mail is configured)")

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["package"].queryset = Package.objects.filter(is_active=True)

    def clean_slug(self):
        raw = self.cleaned_data.get("slug") or self.data.get("name", "")
        slug = slugify(raw)
        if not slug:
            raise forms.ValidationError("Could not derive a slug; enter one.")
        if Organization.objects.filter(slug=slug).exists():
            raise forms.ValidationError("An organisation with this slug already exists.")
        return slug

    def clean_lead_prefix(self):
        p = self.cleaned_data["lead_prefix"].upper().strip()
        if not re.fullmatch(r"[A-Z]{2,5}", p):
            raise forms.ValidationError("Use 2-5 capital letters.")
        if Organization.objects.filter(lead_prefix=p).exists():
            raise forms.ValidationError("Another organisation already uses this prefix. Lead IDs must stay unambiguous.")
        return p

    def clean_admin_username(self):
        u = self.cleaned_data["admin_username"].strip()
        if User._default_manager.filter(username__iexact=u).exists():
            raise forms.ValidationError("That username is already taken (usernames are unique across the platform).")
        return u

    def clean_admin_email(self):
        e = self.cleaned_data["admin_email"].strip()
        if User._default_manager.filter(email__iexact=e).exists():
            raise forms.ValidationError("That e-mail address already belongs to another account.")
        return e


class SubscriptionForm(forms.ModelForm):
    class Meta:
        model = OrganizationSubscription
        fields = ["package", "status", "start_date", "expiry_date", "user_limit"]
        widgets = {"package": forms.Select(attrs=W), "status": forms.Select(attrs=W),
                   "start_date": forms.DateInput(attrs={**W, "type": "date"}, format="%Y-%m-%d"),
                   "expiry_date": forms.DateInput(attrs={**W, "type": "date"}, format="%Y-%m-%d"),
                   "user_limit": forms.NumberInput(attrs=W)}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["package"].queryset = Package.objects.filter(is_active=True)

    def clean(self):
        c = super().clean()
        if c.get("start_date") and c.get("expiry_date") and c["expiry_date"] < c["start_date"]:
            self.add_error("expiry_date", "Expiry cannot be before the start date.")
        return c


class PackageForm(forms.ModelForm):
    products = forms.MultipleChoiceField(choices=PRODUCTS, widget=forms.CheckboxSelectMultiple)

    class Meta:
        model = Package
        fields = ["code", "name", "products", "default_user_limit", "description", "is_active"]
        widgets = {"code": forms.TextInput(attrs=W), "name": forms.TextInput(attrs=W), "default_user_limit": forms.NumberInput(attrs=W),
                   "description": forms.TextInput(attrs=W)}

    def clean_code(self):
        code = self.cleaned_data["code"]
        if self.instance.pk and code != self.instance.code:
            raise forms.ValidationError("A package code cannot be changed.")
        return code


class OrgAdminAddForm(forms.Form):
    username = forms.CharField(max_length=150, widget=forms.TextInput(attrs=W))
    email = forms.EmailField(widget=forms.EmailInput(attrs=W))
    first_name = forms.CharField(max_length=60, widget=forms.TextInput(attrs=W))
    last_name = forms.CharField(max_length=60, required=False, widget=forms.TextInput(attrs=W))

    def clean_username(self):
        u = self.cleaned_data["username"].strip()
        if User._default_manager.filter(username__iexact=u).exists():
            raise forms.ValidationError("That username is already taken.")
        return u

    def clean_email(self):
        e = self.cleaned_data["email"].strip()
        if User._default_manager.filter(email__iexact=e).exists():
            raise forms.ValidationError("That e-mail address already belongs to another account.")
        return e
