from decimal import Decimal, ROUND_HALF_UP
from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from crm.filters import PAGE_SIZE
from .audit import platform_audit
from .owner_security import reauth_required
from .decorators import platform_owner_required
from .models import Coupon, CouponRedemption, Organization, PlanPrice


@transaction.atomic
def redeem(coupon_id, organization, price):
    c = Coupon.objects.select_for_update().get(pk=coupon_id)
    if not c.is_active or (c.expires_on and c.expires_on < timezone.localdate()):
        raise ValidationError("Coupon is disabled or expired.")
    if c.redemptions.count() >= c.max_uses:
        raise ValidationError("Coupon usage limit reached.")
    if c.redemptions.filter(organization=organization).exists():
        raise ValidationError("This organisation already used the coupon.")
    off = c.value if c.kind == "fixed" else price.price * c.value / 100
    off = min(Decimal(off), Decimal(price.price)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return CouponRedemption.objects.create(coupon=c, organization=organization, price=price,
                                           discount=off, final_amount=price.price - off)


class CouponForm(forms.ModelForm):
    class Meta:
        model = Coupon
        fields = ["code", "kind", "value", "expires_on", "max_uses"]
        widgets = {"expires_on": forms.DateInput(attrs={"type": "date"})}


class RedeemForm(forms.Form):
    coupon = forms.ModelChoiceField(Coupon.objects.filter(is_active=True).order_by("code"))
    organization = forms.ModelChoiceField(Organization.objects.order_by("name"))
    price = forms.ModelChoiceField(PlanPrice.objects.filter(is_active=True).order_by("name"))


@platform_owner_required
@reauth_required
def coupons(request):
    action = request.POST.get("action")
    form = CouponForm(request.POST if action == "create" else None)
    apply = RedeemForm(request.POST if action == "redeem" else None)
    if action == "create" and form.is_valid():
        c = form.save()
        platform_audit(request, "coupon_created", detail=c.code)
        return redirect("platform:coupons")
    if action == "redeem" and apply.is_valid():
        d = apply.cleaned_data
        try:
            r = redeem(d["coupon"].pk, d["organization"], d["price"])
        except ValidationError as e:
            apply.add_error(None, e)
        else:
            platform_audit(request, "coupon_redeemed", detail=f"{r.coupon.code} org#{r.organization_id}")
            messages.success(request, f"Discount ₹{r.discount}; payable ₹{r.final_amount}.")
            return redirect("platform:coupons")
    pager = lambda qs, key: Paginator(qs, PAGE_SIZE).get_page(request.GET.get(key))
    return render(request, "platform/coupons.html", {
        "pf_active": "coupons", "form": form, "apply": apply,
        "page": pager(Coupon.objects.order_by("-id"), "page"),
        "history": pager(CouponRedemption.objects.select_related("coupon", "organization"), "h")})


@platform_owner_required
@require_POST
@reauth_required
def toggle(request, pk):
    c = get_object_or_404(Coupon, pk=pk)
    c.is_active = not c.is_active
    c.save(update_fields=["is_active"])
    platform_audit(request, "coupon_toggled", detail=c.code)
    return redirect("platform:coupons")
