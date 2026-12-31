import logging, re, secrets, string
from datetime import timedelta
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.http import require_POST

from crm import auth_tokens
from crm.models import AuthToken
from crm.filters import PAGE_SIZE
from .audit import platform_audit
from .owner_security import reauth_required
from .decorators import platform_owner_required
from .models import DemoRequest, Organization, Package, get_platform_setting
from .services import create_organization, email_is_configured
from .throttle import client_ip

log = logging.getLogger("tenancy")


class DemoForm(forms.ModelForm):
    website = forms.CharField(required=False)  # honeypot

    class Meta:
        model = DemoRequest
        fields = ["full_name", "company", "email", "mobile", "city", "category", "employees", "monthly_leads", "requirements", "message"]

    HINTS = {"full_name": ("Your name", "name"), "company": ("Business name", "organization"), "email": ("you@company.com", "email"),
             "mobile": ("98765 43210", "tel-national"), "city": ("Kota", "address-level2"), "category": ("Loan consultancy, DSA, ...", "off"),
             "employees": ("5", "off"), "monthly_leads": ("100", "off"), "requirements": ("What should the CRM help you with?", "off"),
             "message": ("Anything else we should know", "off")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, (placeholder, autocomplete) in self.HINTS.items():
            attrs = self.fields[name].widget.attrs
            attrs.update(placeholder=placeholder, autocomplete=autocomplete)
            if name in ("requirements", "message"):
                attrs["rows"] = 3
        self.fields["mobile"].widget.input_type = "tel"
        self.fields["website"].widget.attrs.update(tabindex="-1", autocomplete="off")

    def clean_email(self):
        return self.cleaned_data["email"].lower()

    def clean_mobile(self):
        m = re.sub(r"[\s-]", "", self.cleaned_data["mobile"])
        m = re.sub(r"^(\+91|91(?=\d{10}$)|0)", "", m)
        if not re.fullmatch(r"[6-9]\d{9}", m):
            raise forms.ValidationError("Enter a valid 10-digit Indian mobile number.")
        return m


def _mail(to, subject, body):
    if not (to and email_is_configured()):
        return False
    try:
        send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, to, fail_silently=False)
        return True
    except Exception:
        log.exception("demo e-mail failed")
        return False


def request_demo(request):
    form = DemoForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d, ip = form.cleaned_data, client_ip(request)
        hour = timezone.now() - timedelta(hours=1)
        if d["website"] or DemoRequest.objects.filter(ip=ip, created_at__gte=hour).count() >= 5:
            form.add_error(None, "Too many requests. Please try again later.")
        elif DemoRequest.objects.filter(Q(email=d["email"]) | Q(mobile=d["mobile"]), status="pending").exists():
            form.add_error(None, "A request with this email or mobile number is already under review.")
        else:
            try:
                with transaction.atomic():
                    obj = form.save(commit=False)
                    obj.ip = ip
                    obj.save()
            except IntegrityError:
                form.add_error(None, "A request with this email is already under review.")
            else:
                to = get_platform_setting("platform_support_email")
                owners = [to] if to else list(get_user_model().objects.filter(is_superuser=True, is_active=True)
                                              .exclude(email="").values_list("email", flat=True))
                _mail(owners, f"New demo request {obj.ref}", f"{obj.company} ({obj.full_name}, {obj.mobile})")
                return render(request, "auth/request_demo.html", {"done": obj})
    return render(request, "auth/request_demo.html", {"form": form})


@platform_owner_required
def demo_list(request):
    status, q = request.GET.get("status", ""), request.GET.get("q", "").strip()
    qs = DemoRequest.objects.all()
    if status:
        qs = qs.filter(status=status)
    if q:
        qs = qs.filter(Q(company__icontains=q) | Q(full_name__icontains=q) | Q(email__icontains=q) | Q(mobile__icontains=q))
    counts = {k: DemoRequest.objects.filter(status=k).count() for k, _ in DemoRequest.STATUSES}
    return render(request, "platform/demos.html", {"pf_active": "demos", "status": status, "q": q, "counts": counts,
                                                   "page": Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page"))})


def _prefix():
    while True:
        p = "".join(secrets.choice(string.ascii_uppercase) for _ in range(4))
        if not Organization.objects.filter(lead_prefix=p).exists():
            return p


@platform_owner_required
@require_POST
@reauth_required
def demo_decide(request, pk, action):
    User = get_user_model()
    with transaction.atomic():
        d = get_object_or_404(DemoRequest.objects.select_for_update(), pk=pk)
        if d.status != "pending" or action not in ("approve", "reject"):
            messages.info(request, f"{d.ref} was already processed.")
            return redirect("platform:demos")
        d.decided_at = timezone.now()
        if action == "reject":
            d.reason = request.POST.get("reason", "").strip()[:240]
            if not d.reason:
                messages.error(request, "A rejection reason is required.")
                return redirect("platform:demos")
            d.status = "rejected"
            d.save()
            user = None
        else:
            pkg = next((p for p in Package.objects.filter(is_active=True) if "crm" in p.products), None)
            if not pkg or User.objects.filter(Q(username__iexact=d.email) | Q(email__iexact=d.email)).exists():
                messages.error(request, "Cannot approve: no active CRM package, or this email already has an account.")
                return redirect("platform:demos")
            first, _, last = d.full_name.partition(" ")
            result = create_organization(request, {
                "name": d.company, "slug": f"{slugify(d.company)[:60] or 'org'}-{d.pk}", "lead_prefix": _prefix(),
                "contact_person": d.full_name, "email": d.email, "phone": d.mobile, "industry": d.category,
                "admin_username": d.email, "admin_email": d.email, "admin_first_name": first, "admin_last_name": last,
                "package": pkg, "sub_status": "trial", "start_date": timezone.localdate(), "duration_days": 7,
                "user_limit": pkg.default_user_limit, "send_onboarding_email": False})
            user, d.organization, d.status = result["admin"], result["org"], "approved"
            d.save()
        platform_audit(request, f"demo_{d.status}", organization=d.organization, detail=f"{d.ref} {d.company} {d.reason}")
    base = auth_tokens._base_url(request)
    if user:
        _, raw = auth_tokens.issue_token(user, AuthToken.PURPOSE_PASSWORD_RESET, d.email, created_by=request.user)
        link = f"{base}/password-reset/confirm/{raw}/"
        sent = _mail([d.email], "Your Growwex demo is approved", f"Your 7-day trial is active. Username: {d.email}\n"
                     f"Set your password: {link}\nIf the link has expired, use Forgot password on the sign-in page.")
        messages.success(request, f"{d.ref} approved. " + ("Activation email sent." if sent else
                         f"Email NOT sent. Share this one-time link privately: {link}"))
    else:
        sent = _mail([d.email], "Your Growwex demo request", f"We could not approve your request. Reason: {d.reason}")
        messages.success(request, f"{d.ref} rejected. " + ("Applicant emailed." if sent else "Email NOT sent."))
    return redirect("platform:demos")
