import csv
from decimal import Decimal
from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Sum
from django.db.models.functions import TruncMonth
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_POST

from crm.filters import PAGE_SIZE
from .audit import platform_audit
from .owner_security import reauth_required
from .decorators import platform_owner_required
from .models import LedgerEntry

ZERO = Decimal("0.00")


class EntryForm(forms.ModelForm):
    class Meta:
        model = LedgerEntry
        fields = ["kind", "category", "date", "amount", "gst", "fee", "party", "method", "reference", "note"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        for f in self.fields.values():
            f.widget.attrs["class"] = "pf-input"

    def clean(self):
        d = super().clean()
        amount, gst, fee, kind = d.get("amount"), d.get("gst"), d.get("fee"), d.get("kind")
        if None in (amount, gst, fee):
            return d
        if amount < 0 or (amount == 0 and kind != "opening") or gst < 0 or fee < 0 or gst > amount or fee > amount:
            raise forms.ValidationError("Check the amounts: GST and fee cannot exceed the amount, and nothing can be negative.")
        if fee and kind != "income":
            raise forms.ValidationError("A gateway fee applies only to money received.")
        if d.get("date") and d["date"] > timezone.localdate():
            raise forms.ValidationError("The payment date cannot be in the future.")
        if kind == "opening" and LedgerEntry.objects.filter(kind="opening", reversed_at=None).exists():
            raise forms.ValidationError("An opening balance exists. Reverse it before entering a new one.")
        return d


def totals(qs):
    t = {k: {"amount": ZERO, "gst": ZERO, "fee": ZERO} for k in ("income", "refund", "expense")}
    for row in qs.exclude(kind="opening").values("kind").order_by("kind").annotate(a=Sum("amount"), g=Sum("gst"), f=Sum("fee")):
        t[row["kind"]] = {"amount": row["a"], "gst": row["g"], "fee": row["f"]}
    i, r, e = t["income"], t["refund"], t["expense"]
    tax_paid = qs.filter(kind="expense", category="Tax payment").aggregate(s=Sum("amount"))["s"] or ZERO
    revenue = (i["amount"] - i["gst"]) - (r["amount"] - r["gst"])
    expenses = e["amount"] - tax_paid
    return {"collected": i["amount"], "refunds": r["amount"], "gst": i["gst"] - r["gst"], "revenue": revenue, "fees": i["fee"],
            "expenses": expenses, "profit": revenue - i["fee"] - expenses,
            "cash_change": i["amount"] - i["fee"] - r["amount"] - e["amount"]}


def cash_balance():
    live = LedgerEntry.objects.filter(reversed_at=None)
    opening = live.filter(kind="opening").first()
    if not opening:
        return None
    return opening.amount + totals(live.filter(date__gte=opening.date))["cash_change"]   # opening = balance at the START of its date


def _safe(v):
    v = str(v)
    return "'" + v if v.startswith(("=", "+", "-", "@", "\t", "\r")) else v


@platform_owner_required
@reauth_required
def finance(request):
    form = EntryForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        entry = form.save(commit=False)
        entry.created_by = request.user
        entry.save()
        platform_audit(request, "finance_added", detail=f"#{entry.pk} {entry.kind} {entry.amount}")
        messages.success(request, "Entry saved.")
        return redirect("platform:finance")
    qs = LedgerEntry.objects.all()
    dates = {}
    for name, lookup in (("from", "date__gte"), ("to", "date__lte")):
        try:
            dates[name] = parse_date(request.GET.get(name, ""))
        except ValueError:
            dates[name] = None
        if dates[name]:
            qs = qs.filter(**{lookup: dates[name]})
    if request.GET.get("export") == "csv":
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = 'attachment; filename="growwex-ledger.csv"'
        w = csv.writer(resp)
        cols = ["date", "kind", "category", "amount", "gst", "fee", "party", "method", "reference", "note", "reversal_reason"]
        w.writerow(cols + ["reversed"])
        for e in qs:
            w.writerow([_safe(getattr(e, c)) for c in cols] + ["yes" if e.reversed_at else ""])
        platform_audit(request, "finance_exported", detail=f"{dates}")
        return resp
    live = qs.filter(reversed_at=None)
    months = [{"month": m, **totals(live.filter(date__year=m.year, date__month=m.month))} for m in
              live.exclude(kind="opening").annotate(m=TruncMonth("date")).values_list("m", flat=True).order_by("-m").distinct()[:12]]
    return render(request, "platform/finance.html", {
        "pf_active": "finance", "form": form, "dates": dates, "months": months, "cash": cash_balance(),
        "has_data": live.exclude(kind="opening").exists(), "t": totals(live),
        "page": Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page")),
        "qs": "&".join(f"{k}={v}" for k, v in dates.items() if v)})


@platform_owner_required
@require_POST
@reauth_required
def reverse_entry(request, pk):
    entry = get_object_or_404(LedgerEntry, pk=pk, reversed_at=None)
    reason = request.POST.get("reason", "").strip()[:240]
    if reason:
        entry.reversed_at, entry.reversal_reason = timezone.now(), reason
        entry.save(update_fields=["reversed_at", "reversal_reason"])
        platform_audit(request, "finance_reversed", detail=f"#{entry.pk}: {reason}")
    return redirect("platform:finance")
