from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from crm.filters import PAGE_SIZE
from .audit import platform_audit
from .owner_security import reauth_required
from .decorators import platform_owner_required
from .models import PlanPrice


class PriceForm(forms.ModelForm):
    class Meta:
        model = PlanPrice
        fields = ["package", "name", "price", "months", "bonus_months", "renewal_price", "feature_request_fee"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        for f in self.fields.values():
            f.widget.attrs["class"] = "pf-input"


@platform_owner_required
@reauth_required
def prices(request):
    source = PlanPrice.objects.filter(pk=request.GET.get("copy") if request.GET.get("copy", "").isdigit() else None).first()
    initial = {k: getattr(source, k) for k in PriceForm.Meta.fields} if source else None
    form = PriceForm(request.POST or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        p = form.save()
        platform_audit(request, "price_created", detail=f"#{p.pk} {p.name} INR {p.price}")
        messages.success(request, "Price version saved.")
        return redirect("platform:prices")
    return render(request, "platform/prices.html", {"pf_active": "prices", "form": form,
                  "page": Paginator(PlanPrice.objects.select_related("package"), PAGE_SIZE).get_page(request.GET.get("page"))})


@platform_owner_required
@require_POST
@reauth_required
def price_toggle(request, pk):
    p = get_object_or_404(PlanPrice, pk=pk)
    p.is_active = not p.is_active
    p.save(update_fields=["is_active"])
    platform_audit(request, "price_restored" if p.is_active else "price_archived", detail=f"#{p.pk} {p.name}")
    return redirect("platform:prices")
