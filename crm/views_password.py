"""Signed-in password change using Django's own form and view (old password + configured validators)."""
from django.contrib import messages
from django.contrib.auth.views import PasswordChangeView
from django.urls import reverse_lazy


class ChangePasswordView(PasswordChangeView):
    template_name = "auth/password_change.html"
    success_url = reverse_lazy("password_change")

    def form_valid(self, form):
        response = super().form_valid(form)      # saves and keeps THIS session; other sessions stop validating
        messages.success(self.request, "Password changed.")
        return response
