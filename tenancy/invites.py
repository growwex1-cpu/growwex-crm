"""Per-organisation invitations: the only self-service way to get an account. Public sign-up stays closed."""
import hashlib
import secrets

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.mail import send_mail
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .audit import platform_audit
from .context import organization_context
from .models import Invitation, OrganizationMembership
from .owner_security import reauth_required
from .packages import can_add_user
from .services import email_is_configured
from .views_org import org_admin_required

VALID_DAYS = 3


def _hash(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


class InviteForm(forms.Form):
    email = forms.EmailField(label="E-mail address to invite")


class AcceptForm(forms.Form):
    first_name = forms.CharField(max_length=60, label="Your name")
    password1 = forms.CharField(widget=forms.PasswordInput, label="Password")
    password2 = forms.CharField(widget=forms.PasswordInput, label="Repeat password")

    def clean(self):
        data = super().clean()
        if data.get("password1") and data["password1"] != data.get("password2"):
            self.add_error("password2", "The two passwords do not match.")
        elif data.get("password1"):
            try:
                validate_password(data["password1"])
            except forms.ValidationError as exc:
                self.add_error("password1", exc)
        return data


@never_cache
@org_admin_required
@reauth_required
def invitations(request):
    org = request.organization
    form = InviteForm(request.POST or None)
    link = None
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].lower()
        User = get_user_model()
        if User.objects.filter(email__iexact=email).exists() or User.objects.filter(username__iexact=email).exists():
            form.add_error("email", "An account with this e-mail already exists.")
        elif not can_add_user(org.pk):
            form.add_error("email", "Your package's user limit is reached.")
        else:
            Invitation.objects.filter(organization=org, email=email, accepted_at__isnull=True, revoked_at__isnull=True).update(revoked_at=timezone.now())
            raw = secrets.token_urlsafe(32)
            Invitation.objects.create(organization=org, email=email, token_hash=_hash(raw), invited_by=request.user,
                                      expires_at=timezone.now() + timezone.timedelta(days=VALID_DAYS))
            link = request.build_absolute_uri(f"/invite/{raw}/")
            platform_audit(request, "invitation_created", detail=f"staff invitation for {email}")
            if email_is_configured():
                send_mail(f"You are invited to {org.name} on Growwex CRM", f"Set your password here (valid {VALID_DAYS} days):\n{link}", None, [email], fail_silently=True)
            form = InviteForm()
    return render(request, "org/invitations.html", {"form": form, "link": link, "active_page": "org_dashboard",
                                                    "rows": Invitation.objects.filter(organization=org)[:10]})


@org_admin_required
@require_POST
def revoke(request, pk):
    row = get_object_or_404(Invitation, pk=pk, organization=request.organization, accepted_at__isnull=True)
    row.revoked_at = timezone.now()
    row.save(update_fields=["revoked_at"])
    platform_audit(request, "invitation_revoked", detail=row.email)
    messages.success(request, "Invitation revoked.")
    return redirect("orgadmin:invitations")


def _usable(raw):
    if not 20 <= len(raw) <= 100:
        return None
    row = Invitation.objects.select_related("organization").filter(token_hash=_hash(raw)).first()
    if row is None or row.state != "Pending" or getattr(row.organization, "status", "active") != "active":
        return None
    return row


@never_cache
def accept(request, token):
    from crm import rbac
    from crm.models import StaffProfile

    row = _usable(token)
    if row is None or request.user.is_authenticated:
        return render(request, "org/invite_accept.html", {"invalid": row is None, "signed_in": row is not None}, status=200)
    form = AcceptForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        User = get_user_model()
        with transaction.atomic():
            row = Invitation.objects.select_for_update().get(pk=row.pk)
            if row.state != "Pending":
                raise Http404()
            if User.objects.filter(username__iexact=row.email).exists() or User.objects.filter(email__iexact=row.email).exists():
                form.add_error(None, "An account with this e-mail already exists. Use Forgot password.")
            elif not can_add_user(row.organization_id):
                form.add_error(None, "This organisation has no free user seat. Ask your admin.")
            else:
                with organization_context(row.organization):
                    user = User.objects.create_user(username=row.email, email=row.email, password=form.cleaned_data["password1"],
                                                    first_name=form.cleaned_data["first_name"])
                    profile, _ = StaffProfile.objects.get_or_create(user=user)
                    profile.status, profile.email_verified, profile.email_verified_at = StaffProfile.STATUS_ACTIVE, True, timezone.now()
                    profile.save()
                    role = rbac.role_for_choice("staff")           # never admin: invitations create staff only
                    if role is not None:
                        rbac.apply_role(user, role)
                OrganizationMembership.objects.filter(user=user, organization=row.organization).update(org_role="member", is_active=True)
                row.accepted_at = timezone.now()
                row.save(update_fields=["accepted_at"])
                messages.success(request, "Your account is ready. Please sign in.")
                return redirect("login")
    return render(request, "org/invite_accept.html", {"form": form, "invite": row})
