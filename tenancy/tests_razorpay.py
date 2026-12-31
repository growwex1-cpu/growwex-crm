import hashlib, hmac, json, os
from decimal import Decimal as D
from unittest import mock
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from .models import LedgerEntry, PlatformOwner

URL = "/api/payments/razorpay/webhook/"
ENV = {"RAZORPAY_WEBHOOK_SECRET": "whsec", "RAZORPAY_GST_PERCENT": "18"}
BODY = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
    "id": "pay_1", "amount": 11800, "fee": 236, "currency": "INR", "created_at": 1765000000, "notes": []}}}})


@override_settings(SECURE_SSL_REDIRECT=False)
class Webhook(TestCase):
    def send(self, sig=None):
        sig = sig or hmac.new(b"whsec", BODY.encode(), hashlib.sha256).hexdigest()
        return self.client.post(URL, BODY, content_type="application/json", HTTP_X_RAZORPAY_SIGNATURE=sig)

    def test_signature_and_exactly_once(self):
        PlatformOwner.objects.get_or_create(user=get_user_model().objects.create_user("own", is_superuser=True))
        with mock.patch.dict(os.environ, {"RAZORPAY_WEBHOOK_SECRET": ""}):
            self.assertEqual(self.send().status_code, 503)
        with mock.patch.dict(os.environ, ENV):
            self.assertEqual(self.send("forged").status_code, 400)
            self.send()
            self.send()
        e = LedgerEntry.objects.get()
        self.assertEqual((e.amount, e.gst, e.fee), (D("118"), D("18"), D("2.36")))
