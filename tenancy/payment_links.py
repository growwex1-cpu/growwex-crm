"""Razorpay Payment Links for Growwex invoices (POST /v1/payment_links/). The money is recorded only when the SIGNED
webhook says it arrived (tenancy/razorpay.py), never because a link was made or a browser came back."""
import logging
import os
from decimal import Decimal

import requests
from django.utils import timezone

log = logging.getLogger("tenancy")
API = "https://api.razorpay.com/v1/payment_links/"


class PaymentLinkError(Exception):
    pass


def _keys():
    return os.environ.get("RAZORPAY_KEY_ID", ""), os.environ.get("RAZORPAY_KEY_SECRET", "")


def is_configured():
    return all(_keys())


def create_payment_link(invoice):
    if not is_configured():
        raise PaymentLinkError("Razorpay keys are not configured (RAZORPAY_KEY_ID, RAZORPAY_KEY_SECRET).")
    body = {
        "amount": int((invoice.balance * Decimal(100)).to_integral_value()),      # paise
        "currency": "INR", "accept_partial": False,
        "reference_id": f"{invoice.number}-{int(timezone.now().timestamp())}",    # Razorpay wants it unique per link
        "description": f"Invoice {invoice.number}",
        "customer": {k: v for k, v in (("name", invoice.bill_to.get("name")), ("email", invoice.bill_to.get("email"))) if v},
        "notify": {"sms": False, "email": False},
        "notes": {"growwex_invoice": invoice.number},
    }
    try:
        response = requests.post(API, json=body, auth=_keys(), timeout=15)
        response.raise_for_status()
        url = response.json()["short_url"]
    except (requests.RequestException, KeyError, ValueError) as exc:
        log.warning("razorpay payment link failed for %s: %s", invoice.number, type(exc).__name__)
        raise PaymentLinkError("Razorpay could not create the link. Check the keys and try again.") from exc
    return url
