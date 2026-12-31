from decimal import Decimal as D
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from .finance import cash_balance, totals
from .models import LedgerEntry, Organization
from .services import create_org_admin


@override_settings(SECURE_SSL_REDIRECT=False)
class Finance(TestCase):
    def test_maths_duplicates_and_access(self):
        user, _ = create_org_admin(Organization.objects.first(), "boss", "b@example.com", "Boss")
        today = timezone.localdate()

        def add(kind, amount, category="Other", date=today, **kw):
            return LedgerEntry.objects.create(kind=kind, amount=D(amount), category=category, date=date, created_by=user, **kw)

        self.assertIsNone(cash_balance())
        add("opening", "1000", date=today - timezone.timedelta(days=1))
        add("income", "118", gst=D("18"), fee=D("2"), reference="pay_1")
        add("refund", "59", gst=D("9"))
        add("expense", "20")          # same day as income; an opening-day entry is counted below
        add("income", "5", date=today - timezone.timedelta(days=1))
        add("expense", "9", category="Tax payment")
        t = totals(LedgerEntry.objects.all())
        self.assertEqual((t["revenue"], t["gst"], t["profit"]), (D("55"), D("9"), D("33")))
        self.assertEqual(cash_balance(), D("1033"))
        with self.assertRaises(IntegrityError), transaction.atomic():
            add("income", "118", reference="pay_1")
        self.client.force_login(user)
        self.assertEqual(self.client.get("/platform/finance/").status_code, 403)
        self.assertEqual(self.client.post("/platform/finance/1/reverse/", {"reason": "x"}).status_code, 403)
