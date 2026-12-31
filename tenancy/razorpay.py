"""Signed Razorpay webhook -> Growwex ledger, exactly once. Only for a Razorpay account that collects Growwex's OWN money."""
import hashlib, hmac, json, logging, os
from datetime import datetime
from decimal import Decimal, InvalidOperation
from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .invoices import _recount
from .models import Invoice, InvoicePayment, LedgerEntry, PlatformOwner

log = logging.getLogger("tenancy")
EVENTS = {"payment.captured": ("payment", "income"), "refund.processed": ("refund", "refund")}
CATEGORIES = {"new": "Subscription - new", "renewal": "Subscription - renewal"}


def _rupees(paise):
    return (Decimal(int(paise or 0)) / 100).quantize(Decimal("0.01"))


def _settle_invoice(body, owner):
    """A Growwex payment link was paid: add the receipt to its invoice, exactly once."""
    try:
        link = body["payload"]["payment_link"]["entity"]
        item = body["payload"]["payment"]["entity"]
        number = (link.get("notes") or {}).get("growwex_invoice")
        amount, ref, currency = _rupees(item["amount"]), item["id"], item["currency"]
    except (KeyError, TypeError, ValueError, AttributeError):
        return HttpResponse("bad payload", status=400)
    if not number or currency != "INR":
        return HttpResponse("ignored")
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().filter(number=number).first()
        if invoice is None:
            log.error("razorpay %s names unknown invoice: record it by hand", ref)
            return HttpResponse("ignored")
        if InvoicePayment.objects.filter(invoice=invoice, reference=ref).exists():      # reversed ones count as seen
            return HttpResponse("duplicate")
        if invoice.cancelled_at or amount > invoice.balance:
            log.error("razorpay %s does not fit invoice %s (cancelled or more than due): reconcile by hand", ref, number)
            return HttpResponse("needs manual review")
        InvoicePayment.objects.create(invoice=invoice, amount=amount, method="razorpay", reference=ref, recorded_by=owner.user)
        _recount(invoice)
    return HttpResponse("recorded")


@csrf_exempt
@require_POST
def webhook(request):
    secret, rate = os.environ.get("RAZORPAY_WEBHOOK_SECRET", ""), os.environ.get("RAZORPAY_GST_PERCENT", "")
    owner = PlatformOwner.objects.filter(is_active=True).first()
    try:
        rate = Decimal(rate)
    except InvalidOperation:
        rate = None
    if not secret or rate is None or not 0 <= rate < 100 or owner is None:
        return HttpResponse("awaiting configuration", status=503)   # Razorpay retries
    expected = hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), request.headers.get("X-Razorpay-Signature", "").encode()):
        return HttpResponse("bad signature", status=400)
    try:
        body = json.loads(request.body)
        if body["event"] == "payment.failed":
            log.warning("razorpay payment failed: %s", body.get("payload", {}).get("payment", {}).get("entity", {}).get("id"))
            return HttpResponse("noted")                                  # nothing was received: nothing is recorded
        if body["event"] == "payment_link.paid":
            return _settle_invoice(body, owner)
        if body["event"] not in EVENTS:
            return HttpResponse("ignored")
        name, kind = EVENTS[body["event"]]
        item = body["payload"][name]["entity"]
        if item["currency"] != "INR":
            log.error("razorpay %s is not INR: record it by hand", item["id"])
            return HttpResponse("ignored")
        amount, ref = _rupees(item["amount"]), item["id"]
        notes = item.get("notes") or {}
        kind_note = notes.get("growwex_type") if isinstance(notes, dict) else None
        date = timezone.localtime(datetime.fromtimestamp(item["created_at"], tz=timezone.get_current_timezone())).date()
    except (KeyError, TypeError, ValueError):
        return HttpResponse("bad payload", status=400)
    # A reversed row still counts as seen, so a replay can never bring it back.
    if LedgerEntry.objects.filter(kind=kind, reference=ref).exists():
        return HttpResponse("duplicate")
    try:
        with transaction.atomic():
            LedgerEntry.objects.create(
                kind=kind, category=CATEGORIES.get(kind_note, "Other income") if kind == "income" else "Other",
                date=date, amount=amount, gst=(amount * rate / (100 + rate)).quantize(Decimal("0.01")),
                fee=_rupees(item.get("fee")) if kind == "income" else 0, method=str(item.get("method") or "Razorpay")[:40],
                reference=ref, party=str(item.get("email") or "")[:160], note="Razorpay webhook", created_by=owner.user)
    except IntegrityError:
        return HttpResponse("duplicate")
    return HttpResponse("recorded")
