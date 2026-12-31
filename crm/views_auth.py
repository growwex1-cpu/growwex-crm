"""Forgot password + e-mail verification (public pages; tokens are verified in crm/auth_tokens.py)."""
from contextlib import nullcontext
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth import password_validation
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from tenancy.context import organization_context

from . import auth_tokens, services
from .models import AuthToken, StaffProfile

TEXT = {"class": "form-control"}


class ResetRequestForm(forms.Form):
    email = forms.EmailField(max_length=254, widget=forms.EmailInput(
        attrs={**TEXT, "autocomplete": "email", "autocapitalize": "none", "spellcheck": "false", "placeholder": "you@company.com"}))


class NewPasswordForm(forms.Form):
    new_password1 = forms.CharField(label="New password", strip=False,
                                    widget=forms.PasswordInput(attrs={**TEXT, "autocomplete": "new-password"}))
    new_password2 = forms.CharField(label="Confirm new password", strip=False,
                                    widget=forms.PasswordInput(attrs={**TEXT, "autocomplete": "new-password"}))

    def __init__(self, user, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user

    def clean(self):
        cleaned = super().clean()
        p1, p2 = cleaned.get("new_password1"), cleaned.get("new_password2")
        if p1 and p2:
            if p1 != p2:
                self.add_error("new_password2", "The two passwords don't match.")
            else:
                try:
                    password_validation.validate_password(p1, self.user)
                except forms.ValidationError as exc:
                    self.add_error("new_password1", exc)
        return cleaned


def _private(response):
    """A page carrying a secret in its URL must not be cached or leak the URL through the Referer header."""
    response["Referrer-Policy"] = "no-referrer"
    response["Cache-Control"] = "no-store"
    return response


@never_cache
@require_http_methods(["GET", "POST"])
def password_reset_request(request):
    if request.method == "POST":
        form = ResetRequestForm(request.POST)
        if form.is_valid():
            auth_tokens.request_password_reset(form.cleaned_data["email"], request)
            # Same redirect whether or not the account exists, was rate-limited, or the e-mail was handed over.
            return redirect("password_reset_done")
    else:
        form = ResetRequestForm()
    return render(request, "auth/password_reset_form.html", {"form": form})


@never_cache
def password_reset_done(request):
    return render(request, "auth/password_reset_done.html")


def _in_token_org(view):
    """Run a signed-link page inside the organisation that owns the link (an unknown link simply shows "invalid")."""
    @wraps(view)
    def wrapped(request, token):
        org = auth_tokens.token_org(token)
        with (organization_context(org) if org else nullcontext()):
            return view(request, token)
    return wrapped


@never_cache
@require_http_methods(["GET", "POST"])
@_in_token_org
def password_reset_confirm(request, token):
    record = auth_tokens.lookup(token, AuthToken.PURPOSE_PASSWORD_RESET)
    if record is None:
        return _private(render(request, "auth/password_reset_confirm.html", {"validlink": False}, status=200))
    user = record.user
    if request.method == "POST":
        form = NewPasswordForm(user, request.POST)
        if form.is_valid():
            if not auth_tokens.consume(record):          # a second tab / double submit already used it
                return _private(render(request, "auth/password_reset_confirm.html", {"validlink": False}))
            user.set_password(form.cleaned_data["new_password1"])
            user.save(update_fields=["password"])        # also invalidates every existing session of this user
            profile = getattr(user, "staff_profile", None)
            if profile is not None and not profile.email_verified and record.email.lower() == (user.email or "").lower():
                # They just proved they control this inbox.
                profile.email_verified, profile.email_verified_at = True, timezone.now()
                profile.save(update_fields=["email_verified", "email_verified_at"])
            services.log_audit(user, "password_reset_completed", f"Password reset completed for {user.username}",
                               {"via": "admin_link" if record.created_by_id else "forgot_password"}, "user", user.pk)
            auth_tokens.notify_password_changed(user, auth_tokens._base_url(request), by_admin=bool(record.created_by_id))
            return redirect("password_reset_complete")
    else:
        form = NewPasswordForm(user)
    return _private(render(request, "auth/password_reset_confirm.html", {"validlink": True, "form": form}))


@never_cache
def password_reset_complete(request):
    return render(request, "auth/password_reset_complete.html")


@never_cache
@require_http_methods(["GET", "POST"])
@_in_token_org
def email_verify(request, token):
    """GET only shows a button; the POST verifies. (Mail scanners that pre-fetch links therefore can't verify by accident.)"""
    record = auth_tokens.lookup(token, AuthToken.PURPOSE_VERIFY_EMAIL)
    if record is None:
        return _private(render(request, "auth/email_verified.html", {"state": "invalid"}))
    user = record.user
    if (user.email or "").lower() != record.email.lower():
        return _private(render(request, "auth/email_verified.html", {"state": "invalid"}))   # address changed since
    if request.method == "POST":
        if auth_tokens.consume(record):
            profile, _ = StaffProfile.objects.get_or_create(user=user)
            profile.email_verified, profile.email_verified_at = True, timezone.now()
            profile.save(update_fields=["email_verified", "email_verified_at"])
            services.log_audit(user, "email_verified", f"E-mail verified for {user.username}", {}, "user", user.pk)
        return _private(render(request, "auth/email_verified.html", {"state": "done"}))
    return _private(render(request, "auth/email_verified.html", {"state": "confirm", "email": record.email}))
