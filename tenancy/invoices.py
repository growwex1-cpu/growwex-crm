"""Growwex invoices: Super Admin only. All money is Decimal; totals are computed here, never taken from the browser."""
import logging
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import F, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .audit import platform_audit
from .decorators import platform_owner_required
from .models import BillingProfile, Invoice, InvoiceCustomer, InvoiceItem, InvoicePayment, InvoiceSequence, Organization
from .owner_security import reauth_required
from .payment_links import PaymentLinkError, create_payment_link, is_configured as razorpay_ready
from .services import email_is_configured

log = logging.getLogger("tenancy")

CENT = Decimal("0.01")
PAGE_SIZE = 10
ZERO = Decimal("0.00")
STATUSES = [("paid", "Paid"), ("unpaid", "Unpaid"), ("partial", "Partially paid"), ("overdue", "Overdue"), ("cancelled", "Cancelled")]


def money(value):
    return Decimal(value).quantize(CENT, ROUND_HALF_UP)


def profile():
    return BillingProfile.objects.get_or_create(pk=1)[0]


def missing_details(p):
    names = [("address", "business address"), ("bank_name", "bank name"), ("account_holder", "account holder"),
             ("account_number", "account number"), ("ifsc", "IFSC"), ("upi_id", "UPI ID")]
    return [label for field, label in names if not getattr(p, field)]


class ProfileForm(forms.ModelForm):
    class Meta:
        model = BillingProfile
        exclude = ["updated_at"]
        widgets = {k: forms.Textarea(attrs={"rows": 3}) for k in ("payment_terms", "terms", "refund_policy")}

    def clean(self):
        data = super().clean()
        data["gstin"] = (data.get("gstin") or "").strip().upper()
        rate = data.get("gst_rate") or 0
        if data.get("gst_registered"):
            if len(data["gstin"]) != 15:
                self.add_error("gstin", "Enter your 15-character GSTIN, or untick GST registered.")
            if not 0 < rate <= 40:
                self.add_error("gst_rate", "Enter the GST rate to charge.")
        else:
            data["gstin"], data["gst_rate"] = "", 0      # not registered: no GSTIN is printed and no tax is charged
        return data


class CustomerForm(forms.ModelForm):
    class Meta:
        model = InvoiceCustomer
        fields = ["name", "contact_person", "address", "email", "phone", "organization"]


class InvoiceForm(forms.ModelForm):
    class Meta:
        model = Invoice
        fields = ["customer", "invoice_type", "issue_date", "due_date", "notes"]
        widgets = {"issue_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
                   "due_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def clean(self):
        data = super().clean()
        if data.get("issue_date") and data.get("due_date") and data["due_date"] < data["issue_date"]:
            self.add_error("due_date", "Due date cannot be before the invoice date.")
        return data


class ItemForm(forms.ModelForm):
    quantity = forms.DecimalField(min_value=Decimal("0.01"), max_digits=10, decimal_places=2, initial=1)
    unit_price = forms.DecimalField(min_value=0, max_digits=12, decimal_places=2)
    discount = forms.DecimalField(min_value=0, max_digits=12, decimal_places=2, required=False, initial=0)

    class Meta:
        model = InvoiceItem
        fields = ["description", "plan", "duration", "quantity", "unit_price", "discount"]

    def clean(self):
        data = super().clean()
        data["discount"] = data.get("discount") or ZERO
        q, price = data.get("quantity"), data.get("unit_price")
        if q is not None and price is not None:
            if data["discount"] > money(q * price):
                self.add_error("discount", "Discount cannot exceed the line amount.")
            if q * price > Decimal("999999999"):
                self.add_error("unit_price", "Line amount is too large.")
        return data


class _Items(forms.BaseFormSet):
    def clean(self):
        if not any(self.errors) and not [f for f in self.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")]:
            raise forms.ValidationError("Add at least one item.")


ItemSet = forms.formset_factory(ItemForm, formset=_Items, extra=0, min_num=1, max_num=50, validate_max=True, can_delete=True)


class PaymentForm(forms.Form):
    amount = forms.DecimalField(min_value=CENT, max_digits=14, decimal_places=2)
    paid_on = forms.DateField(initial=timezone.localdate, widget=forms.DateInput(attrs={"type": "date"}))
    method = forms.ChoiceField(choices=InvoicePayment.METHODS)
    reference = forms.CharField(max_length=80, required=False, label="Transaction reference")


def compute(rows, tax_rate):
    """rows: dicts with quantity, unit_price, discount. Returns (subtotal, discount_total, tax_amount, total)."""
    subtotal = sum((money(r["quantity"] * r["unit_price"]) for r in rows), ZERO)
    discount = sum((money(r["discount"]) for r in rows), ZERO)
    tax = money((subtotal - discount) * Decimal(tax_rate) / 100)
    return subtotal, discount, tax, subtotal - discount + tax


def next_number(prefix, year):
    """Row lock on the year's counter: two simultaneous saves cannot get the same number."""
    try:
        with transaction.atomic():
            InvoiceSequence.objects.get_or_create(year=year)
    except IntegrityError:
        pass
    seq = InvoiceSequence.objects.select_for_update().get(year=year)
    seq.last += 1
    seq.save(update_fields=["last"])
    return f"{prefix}-{year}-{seq.last:03d}"


def _snapshot_customer(c):
    return {"name": c.name, "contact_person": c.contact_person, "address": c.address, "email": c.email, "phone": c.phone, "code": c.code}


ISSUER_FIELDS = ["business_name", "address", "phone", "email", "header_badge", "bank_name", "account_holder", "account_number", "ifsc",
                 "upi_id", "accepted_methods", "payment_terms", "terms", "refund_policy", "gstin"]


@transaction.atomic
def save_invoice(invoice, rows, user):
    p = profile()
    creating = invoice.pk is None
    if creating:
        invoice.number = next_number(p.number_prefix or "GWX", invoice.issue_date.year)
        invoice.tax_rate = p.gst_rate if p.gst_registered else ZERO
        invoice.created_by = user
    issuer = {f: getattr(p, f) for f in ISSUER_FIELDS}       # bank and address follow the latest details on edit ...
    if not creating:
        issuer["gstin"] = invoice.issuer.get("gstin", "")     # ... but tax status stays as it was when issued
    invoice.issuer = issuer
    invoice.bill_to = _snapshot_customer(invoice.customer)
    invoice.subtotal, invoice.discount_total, invoice.tax_amount, invoice.total = compute(rows, invoice.tax_rate)
    if invoice.total < invoice.amount_paid:
        raise forms.ValidationError(f"Total cannot be less than the amount already received ({invoice.amount_paid}).")
    invoice.save()
    invoice.items.all().delete()
    InvoiceItem.objects.bulk_create([InvoiceItem(invoice=invoice, **{k: r[k] for k in ItemForm.Meta.fields}) for r in rows])
    return invoice


def filtered(params):
    qs = Invoice.objects.select_related("customer")
    q = (params.get("q") or "").strip()[:80]
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(customer__name__icontains=q) | Q(customer__email__icontains=q) | Q(customer__phone__icontains=q))
    if (params.get("customer") or "").isdigit():
        qs = qs.filter(customer_id=params["customer"])
    today, status = timezone.localdate(), params.get("status")
    open_ = Q(cancelled_at__isnull=True, total__gt=F("amount_paid"))
    choice = {"paid": Q(cancelled_at__isnull=True, total__lte=F("amount_paid")), "cancelled": Q(cancelled_at__isnull=False),
              "overdue": open_ & Q(due_date__lt=today), "unpaid": open_ & Q(due_date__gte=today, amount_paid=0),
              "partial": open_ & Q(due_date__gte=today, amount_paid__gt=0)}.get(status)
    return qs.filter(choice) if choice is not None else qs


# --- views -------------------------------------------------------------------------------------------------------
def _ctx(**kw):
    return {"pf_active": "invoices", **kw}


@platform_owner_required
def invoice_list(request):
    qs = filtered(request.GET)
    totals = qs.filter(cancelled_at__isnull=True).aggregate(total=Sum("total"), paid=Sum("amount_paid"))
    customer = InvoiceCustomer.objects.filter(pk=request.GET["customer"]).first() if request.GET.get("customer", "").isdigit() else None
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "invoices/list.html", _ctx(
        statuses=STATUSES, page=Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page")), query=params.urlencode(), params=request.GET, customer=customer,
        billed=totals["total"] or ZERO, received=totals["paid"] or ZERO, outstanding=(totals["total"] or ZERO) - (totals["paid"] or ZERO)))


@platform_owner_required
@reauth_required
def invoice_edit(request, pk=None):
    invoice = get_object_or_404(Invoice, pk=pk, cancelled_at__isnull=True) if pk else Invoice(due_date=timezone.localdate() + timedelta(days=7))
    initial_items = [{f: getattr(i, f) for f in ItemForm.Meta.fields} for i in invoice.items.all()] if pk else []
    if request.method == "POST":
        form, items = InvoiceForm(request.POST, instance=invoice), ItemSet(request.POST, prefix="items", initial=initial_items)
        if form.is_valid() and items.is_valid():
            rows = [f.cleaned_data for f in items.forms if f.cleaned_data and not f.cleaned_data.get("DELETE")]
            try:
                saved = save_invoice(form.save(commit=False), rows, request.user)
            except forms.ValidationError as exc:
                form.add_error(None, exc)
            else:
                platform_audit(request, "invoice_updated" if pk else "invoice_created", detail=f"{saved.number} total {saved.total}")
                messages.success(request, f"Invoice {saved.number} saved.")
                return redirect("platform:invoice_detail", pk=saved.pk)
    else:
        form = InvoiceForm(instance=invoice, initial={"customer": request.GET.get("customer")} if not pk else None)
        items = ItemSet(prefix="items", initial=initial_items)
    p = profile()
    return render(request, "invoices/form.html", _ctx(form=form, items=items, invoice=invoice if pk else None,
                                                      tax_rate=invoice.tax_rate if pk else (p.gst_rate if p.gst_registered else ZERO),
                                                      has_customers=InvoiceCustomer.objects.exists()))


@platform_owner_required
def invoice_detail(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related("customer"), pk=pk)
    return render(request, "invoices/detail.html", _ctx(invoice=invoice, items=invoice.items.all(), payments=invoice.payments.all(),
                                                        pay_form=PaymentForm(initial={"amount": max(invoice.balance, ZERO)}),
                                                        missing=missing_details(profile()), razorpay_ready=razorpay_ready(), email_ready=email_is_configured()))


@platform_owner_required
def invoice_pdf(request, pk):
    from .invoice_pdf import render_pdf
    invoice = get_object_or_404(Invoice.objects.select_related("customer"), pk=pk)
    response = HttpResponse(render_pdf(invoice), content_type="application/pdf")
    how = "inline" if request.GET.get("print") == "1" else "attachment"
    response["Content-Disposition"] = f'{how}; filename="{invoice.number}.pdf"'
    response["Cache-Control"] = "no-store"
    platform_audit(request, "invoice_pdf", detail=invoice.number)
    return response


@platform_owner_required
@require_POST
@reauth_required
def invoice_delete(request, pk):
    """Delete an invoice with no receipts; one with receipts can only be cancelled (the money history must survive)."""
    with transaction.atomic():
        invoice = get_object_or_404(Invoice.objects.select_for_update(), pk=pk)
        if invoice.payments.exists():
            if invoice.amount_paid > 0:
                messages.error(request, "Reverse the payments first. An invoice holding money cannot be cancelled.")
                return redirect("platform:invoice_detail", pk=pk)
            invoice.cancelled_at = timezone.now()
            invoice.save(update_fields=["cancelled_at", "updated_at"])
            platform_audit(request, "invoice_cancelled", detail=invoice.number)
            messages.success(request, f"{invoice.number} cancelled (kept for the record).")
            return redirect("platform:invoice_detail", pk=pk)
        number = invoice.number
        invoice.delete()
    platform_audit(request, "invoice_deleted", detail=number)
    messages.success(request, f"{number} deleted. The number will not be reused.")
    return redirect("platform:invoices")


def _recount(invoice):
    invoice.amount_paid = invoice.payments.filter(reversed_at__isnull=True).aggregate(s=Sum("amount"))["s"] or ZERO
    invoice.save(update_fields=["amount_paid", "updated_at"])


@platform_owner_required
@require_POST
@reauth_required
def payment_add(request, pk):
    form = PaymentForm(request.POST)
    with transaction.atomic():
        invoice = get_object_or_404(Invoice.objects.select_for_update(), pk=pk, cancelled_at__isnull=True)
        if not form.is_valid():
            messages.error(request, "Enter a valid amount, date and method.")
        elif form.cleaned_data["amount"] > invoice.balance:
            messages.error(request, f"Amount is more than the balance due ({invoice.balance}).")
        else:
            payment = InvoicePayment.objects.create(invoice=invoice, recorded_by=request.user, **form.cleaned_data)
            _recount(invoice)
            platform_audit(request, "invoice_payment", detail=f"{invoice.number} {payment.receipt_number} {payment.amount}")
            messages.success(request, f"Receipt {payment.receipt_number} recorded.")
    return redirect("platform:invoice_detail", pk=pk)


@platform_owner_required
@require_POST
@reauth_required
def payment_reverse(request, pk, payment_id):
    with transaction.atomic():
        invoice = get_object_or_404(Invoice.objects.select_for_update(), pk=pk)
        payment = get_object_or_404(InvoicePayment, pk=payment_id, invoice=invoice, reversed_at__isnull=True)
        payment.reversed_at = timezone.now()
        payment.save(update_fields=["reversed_at"])
        _recount(invoice)
    platform_audit(request, "invoice_payment_reversed", detail=f"{invoice.number} {payment.receipt_number}")
    messages.success(request, f"{payment.receipt_number} reversed.")
    return redirect("platform:invoice_detail", pk=pk)


def _send(request, invoice, subject, body):
    """One e-mail with the PDF attached. Reports honestly: nothing is "sent" unless the mail server accepted it."""
    from django.conf import settings
    from django.core.mail import EmailMessage

    from .invoice_pdf import render_pdf
    to = invoice.bill_to.get("email")
    if not to:
        messages.error(request, "This customer has no e-mail address on the invoice.")
        return False
    if not email_is_configured():
        messages.error(request, "E-mail is not configured (EMAIL_HOST). Nothing was sent; download the PDF instead.")
        return False
    mail = EmailMessage(subject, body, settings.DEFAULT_FROM_EMAIL, [to])
    mail.attach(f"{invoice.number}.pdf", render_pdf(invoice), "application/pdf")
    try:
        mail.send(fail_silently=False)
    except Exception:
        log.exception("invoice e-mail failed for %s", invoice.number)
        messages.error(request, "The mail server refused or could not be reached. Nothing was sent.")
        return False
    platform_audit(request, "invoice_emailed", detail=invoice.number)
    messages.success(request, f"Sent to {to}.")
    return True


@platform_owner_required
@require_POST
@reauth_required
def invoice_email(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk, cancelled_at__isnull=True)
    who = invoice.issuer.get("business_name", "Growwex")
    _send(request, invoice, f"Invoice {invoice.number} from {who}",
          f"Hello,\n\nPlease find invoice {invoice.number} attached.\nTotal: Rs {invoice.total}\nBalance due: Rs {invoice.balance}"
          f"\nDue date: {invoice.due_date:%d/%m/%Y}\n\nThank you,\n{who}")
    return redirect("platform:invoice_detail", pk=pk)


@platform_owner_required
@require_POST
@reauth_required
def receipt_email(request, pk, payment_id):
    invoice = get_object_or_404(Invoice, pk=pk)
    r = get_object_or_404(InvoicePayment, pk=payment_id, invoice=invoice, reversed_at__isnull=True)
    who = invoice.issuer.get("business_name", "Growwex")
    _send(request, invoice, f"Payment receipt {r.receipt_number} for invoice {invoice.number}",
          f"Hello,\n\nWe received Rs {r.amount} on {r.paid_on:%d/%m/%Y} ({r.get_method_display()}) against invoice "
          f"{invoice.number}.\nReceipt number: {r.receipt_number}\nBalance due: Rs {invoice.balance}\n\nThank you,\n{who}")
    return redirect("platform:invoice_detail", pk=pk)


@platform_owner_required
@require_POST
@reauth_required
def payment_link(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk, cancelled_at__isnull=True)
    if invoice.balance <= 0:
        messages.error(request, "Nothing is due on this invoice.")
        return redirect("platform:invoice_detail", pk=pk)
    try:
        url = create_payment_link(invoice)
    except PaymentLinkError as exc:
        messages.error(request, str(exc))
    else:
        platform_audit(request, "invoice_payment_link", detail=invoice.number)
        messages.success(request, f"Payment link for Rs {invoice.balance}: {url}")
    return redirect("platform:invoice_detail", pk=pk)


@platform_owner_required
def customer_list(request):
    q = request.GET.get("q", "").strip()[:80]
    qs = InvoiceCustomer.objects.all()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(email__icontains=q) | Q(phone__icontains=q))
    return render(request, "invoices/customers.html", _ctx(page=Paginator(qs, PAGE_SIZE).get_page(request.GET.get("page")), q=q))


@platform_owner_required
@reauth_required
def customer_edit(request, pk=None):
    customer = get_object_or_404(InvoiceCustomer, pk=pk) if pk else None
    form = CustomerForm(request.POST or None, instance=customer)
    form.fields["organization"].queryset = Organization.objects.order_by("name")
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        platform_audit(request, "invoice_customer_saved", detail=saved.code)
        messages.success(request, f"Customer {saved.code} saved.")
        return redirect(f"/platform/invoices/new/?customer={saved.pk}" if not pk else "platform:invoice_customers")
    return render(request, "invoices/simple_form.html", _ctx(form=form, heading="Edit customer" if pk else "New customer"))


@platform_owner_required
@reauth_required
def invoice_settings(request):
    p = profile()
    form = ProfileForm(request.POST or None, instance=p)
    if request.method == "POST" and form.is_valid():
        form.save()
        platform_audit(request, "invoice_settings", detail="business, payment or tax details changed")
        messages.success(request, "Invoice details saved. New invoices will use them.")
        return redirect("platform:invoice_settings")
    return render(request, "invoices/simple_form.html", _ctx(form=form, heading="Invoice details", missing=missing_details(p)))
