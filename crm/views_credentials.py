"""
Staff credentials: username, verified e-mail, password-reset e-mail and direct password set.
Gate: the `staff_credentials` permission AND rbac.can_manage_user (nobody can touch an account with more
management power than their own, and only a Super Admin can touch a Super Admin). Every change is audit-logged.
"""
import re
from datetime import timedelta

from tenancy.access import org_users
from django import forms
from django.contrib import messages
from django.contrib.auth import password_validation
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from . import auth_tokens, rbac, services
from .decorators import permission_required
from .forms import TEXT_WIDGET, sync_username_with_email
from .models import AuthToken, StaffProfile, user_label
from .security_tokens import mask_email

USERNAME_RE = re.compile(r"^[\w.@+-]{3,150}$")
MAX_ADMIN_RESETS_PER_HOUR = 5


class CredentialsForm(forms.Form):
    username = forms.CharField(max_length=150, widget=forms.TextInput(attrs={**TEXT_WIDGET, "autocapitalize": "none", "spellcheck": "false"}))
    email = forms.EmailField(max_length=254, widget=forms.EmailInput(attrs=TEXT_WIDGET))
    mark_verified = forms.BooleanField(
        required=False, label="I have confirmed this e-mail address belongs to this person (mark as verified)")

    def __init__(self, *args, target=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.target = target

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if not USERNAME_RE.match(username):
            raise forms.ValidationError("Use 3-150 letters, digits and . @ + - _ only (no spaces).")
        clash = User.objects.filter(Q(username__iexact=username) | Q(email__iexact=username)).exclude(pk=self.target.pk)
        if clash.exists():
            raise forms.ValidationError("Another account already uses this username.")
        return username

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        clash = User.objects.filter(Q(email__iexact=email) | Q(username__iexact=email)).exclude(pk=self.target.pk)
        if clash.exists():
            raise forms.ValidationError("Another account already uses this e-mail address.")
        return email


class SetPasswordByAdminForm(forms.Form):
    new_password1 = forms.CharField(label="New password", strip=False, widget=forms.PasswordInput(attrs={**TEXT_WIDGET, "autocomplete": "new-password"}))
    new_password2 = forms.CharField(label="Confirm new password", strip=False, widget=forms.PasswordInput(attrs={**TEXT_WIDGET, "autocomplete": "new-password"}))

    def __init__(self, *args, target=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.target = target

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("new_password1"), cleaned.get("new_password2")
        if p1 and p2:
            if p1 != p2:
                self.add_error("new_password2", "The two passwords don't match.")
            else:
                try:
                    password_validation.validate_password(p1, self.target)
                except forms.ValidationError as exc:
                    self.add_error("new_password1", exc)
        return cleaned


def _context(target, cred_form, pw_form):
    profile = getattr(target, "staff_profile", None)
    last_reset = AuthToken.objects.filter(user=target, purpose=AuthToken.PURPOSE_PASSWORD_RESET).order_by("-created_at").first()
    last_verify = AuthToken.objects.filter(user=target, purpose=AuthToken.PURPOSE_VERIFY_EMAIL).order_by("-created_at").first()
    return {
        # The profile is deliberately exposed as target_profile: base.html wraps every page in a {% with %} that rebinds the plain
        # name to the SIGNED-IN user's profile, which would silently replace a context variable of that name (the chip then
        # showed the admin's verification state).
        "active_page": "staff", "target_user": target, "target_profile": profile, "cred_form": cred_form, "pw_form": pw_form,
        "mail_setup": auth_tokens.delivery_setup_summary(),
        "last_reset": last_reset, "last_verify": last_verify, "masked_email": mask_email(target.email),
        "is_self": False,
    }


@permission_required("staff_credentials")
@require_http_methods(["GET", "POST"])
def staff_credentials(request, user_id):
    target = get_object_or_404(org_users(), pk=user_id)
    if not rbac.can_manage_user(request.user, target):
        raise PermissionDenied("You can't manage an account with more access than your own.")
    profile, _ = StaffProfile.objects.get_or_create(user=target)
    is_self = target.pk == request.user.pk
    cred_form = CredentialsForm(initial={"username": target.username, "email": target.email}, target=target)
    pw_form = SetPasswordByAdminForm(target=target)

    if request.method == "POST":
        action = request.POST.get("action", "")

        if action == "save_identity":
            cred_form = CredentialsForm(request.POST, target=target)
            if cred_form.is_valid():
                _save_identity(request, target, profile, cred_form.cleaned_data)
                return redirect("staff_credentials", user_id=target.pk)

        elif action in ("send_reset", "send_verification"):
            if action == "send_reset" and AuthToken.objects.filter(
                    user=target, purpose=AuthToken.PURPOSE_PASSWORD_RESET,
                    created_at__gte=timezone.now() - timedelta(hours=1)).count() >= MAX_ADMIN_RESETS_PER_HOUR:
                messages.error(request, "Too many reset e-mails were requested for this account in the last hour. Try again later.")
            else:
                fn = auth_tokens.send_admin_reset if action == "send_reset" else auth_tokens.send_verification
                ok, msg = fn(target, request.user, request)
                (messages.success if ok else messages.error)(request, msg)
                services.log_audit(
                    request.user, "staff_password_reset_sent" if action == "send_reset" else "staff_verification_sent",
                    f"{'Password reset' if action == 'send_reset' else 'Verification'} e-mail "
                    f"{'sent' if ok else 'FAILED'} for {user_label(target)}",
                    {"to": mask_email(target.email), "delivered": ok}, "user", target.pk)
            return redirect("staff_credentials", user_id=target.pk)

        elif action == "set_password":
            if is_self:
                messages.error(request, "Change your own password from your Profile page.")
                return redirect("staff_credentials", user_id=target.pk)
            pw_form = SetPasswordByAdminForm(request.POST, target=target)
            if pw_form.is_valid():
                target.set_password(pw_form.cleaned_data["new_password1"])
                target.save(update_fields=["password"])      # signs the person out everywhere (session hash changes)
                services.log_audit(request.user, "staff_password_set", f"Password set by admin for {user_label(target)}",
                                   {}, "user", target.pk)
                auth_tokens.notify_password_changed(target, auth_tokens._base_url(request), by_admin=True)
                messages.success(request, "Password updated. The person has been signed out everywhere.")
                return redirect("staff_credentials", user_id=target.pk)
        else:
            messages.error(request, "Unknown action.")
            return redirect("staff_credentials", user_id=target.pk)

    ctx = _context(target, cred_form, pw_form)
    ctx["is_self"] = is_self
    return render(request, "staff/staff_credentials.html", ctx)


@transaction.atomic
def _save_identity(request, target, profile, data):
    old_username, old_email = target.username, target.email
    new_username, new_email = data["username"], data["email"]
    email_changed = new_email.lower() != (old_email or "").lower()

    if new_username == old_username and email_changed:
        sync_username_with_email(target, old_email, new_email)   # keep the e-mail-style login in step, as Staff > Edit does
        new_username = target.username
    target.username = new_username
    target.email = new_email
    target.save(update_fields=["username", "email"])

    verified_before = profile.email_verified
    # The checkbox is an explicit statement ("I confirmed this address"). It starts UNticked every time. A CHANGED
    # address is verified only if it is ticked; an unchanged address that is already verified stays verified.
    profile.email_verified = bool(data["mark_verified"]) if email_changed else (verified_before or bool(data["mark_verified"]))
    if profile.email_verified and not verified_before:
        profile.email_verified_at = timezone.now()
    if not profile.email_verified:
        profile.email_verified_at = None
    profile.save(update_fields=["email_verified", "email_verified_at"])

    if new_username != old_username:
        services.log_audit(request.user, "staff_username_changed", f"Username changed for {user_label(target)}",
                           {"from": old_username, "to": new_username}, "user", target.pk)
    if email_changed:
        AuthToken.objects.filter(user=target, used_at__isnull=True).update(used_at=timezone.now())  # old links die with the old address
        services.log_audit(request.user, "staff_email_changed", f"E-mail changed for {user_label(target)}",
                           {"from": mask_email(old_email), "to": mask_email(new_email), "marked_verified": profile.email_verified},
                           "user", target.pk)
    elif profile.email_verified != verified_before:
        services.log_audit(request.user, "staff_email_verified" if profile.email_verified else "staff_email_unverified",
                           f"E-mail {'verified' if profile.email_verified else 'marked unverified'} for {user_label(target)}",
                           {"email": mask_email(target.email)}, "user", target.pk)
    messages.success(request, "Account details updated." + (" E-mail marked as verified." if profile.email_verified and not verified_before else ""))
