"""Stage 11: integration wiring. External services are MOCKED here; live delivery is verified separately."""
import hashlib
import hmac
import json
import os
import pathlib
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from crm.n8n_integration import _lead_headers

from . import security
from .models import Invoice, InvoiceCustomer, InvoiceItem, InvoicePayment, LedgerEntry, PlatformOwner

User = get_user_model()
ENV = {"RAZORPAY_WEBHOOK_SECRET": "whsec-test", "RAZORPAY_GST_PERCENT": "0", "RAZORPAY_KEY_ID": "rzp_test_x", "RAZORPAY_KEY_SECRET": "s"}


class LeadWebhookAuthTests(TestCase):
    @override_settings(N8N_LEAD_WEBHOOK_URL="https://ours.example/hook", N8N_LEAD_UPDATE_WEBHOOK_URL="", N8N_LEAD_WEBHOOK_KEY="k-123")
    def test_key_goes_only_to_the_platform_url(self):
        payload = {"idempotency_key": "lead-KM-1"}
        self.assertEqual(_lead_headers("https://ours.example/hook", payload)["X-Growwex-Key"], "k-123")
        self.assertNotIn("X-Growwex-Key", _lead_headers("https://tenant.example/hook", payload))

    def test_no_production_address_is_written_in_the_code(self):
        source = pathlib.Path(settings.BASE_DIR, "kota_money", "settings.py").read_text()
        self.assertNotRegex(source, r'https://(?!example\.)[a-z0-9-]+\.app\.n8n\.cloud')


@override_settings(PLATFORM_OWNER_MFA_REQUIRED=False, ATTENDANCE_ENFORCED=False)
class MoneyFlowTests(TestCase):
    def setUp(self):
        PlatformOwner.objects.all().delete()
        self.owner = User.objects.create_user("boss", password="x-Long-pass-91", is_superuser=True)
        PlatformOwner.objects.create(user=self.owner)
        customer = InvoiceCustomer.objects.create(name="Demo", email="pay@example.com")
        self.invoice = Invoice.objects.create(number="GWX-2026-901", customer=customer, due_date=timezone.localdate(), total=Decimal("500.00"),
                                              subtotal=Decimal("500.00"), bill_to={"name": "Demo", "email": "pay@example.com"}, issuer={"business_name": "Growwex"})
        InvoiceItem.objects.create(invoice=self.invoice, description="x", unit_price=Decimal("500"))
        self.client.force_login(self.owner)
        session = self.client.session
        session[security.SESSION_REAUTH_AT] = security.now()
        session.save()

    def hook(self, body, secret="whsec-test"):
        raw = json.dumps(body).encode()
        with mock.patch.dict(os.environ, ENV):
            return Client().post(reverse("razorpay_webhook"), raw, content_type="application/json",
                                 HTTP_X_RAZORPAY_SIGNATURE=hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest())

    def paid(self, pay_id="pay_1", paise=50000, number="GWX-2026-901"):
        return {"event": "payment_link.paid", "payload": {"payment_link": {"entity": {"notes": {"growwex_invoice": number}}},
                                                          "payment": {"entity": {"id": pay_id, "amount": paise, "currency": "INR"}}}}

    def test_signed_payment_settles_the_invoice_exactly_once(self):
        self.assertEqual(self.hook(self.paid()).content, b"recorded")
        self.assertEqual(self.hook(self.paid()).content, b"duplicate")
        self.invoice.refresh_from_db()
        self.assertEqual((self.invoice.status, InvoicePayment.objects.count()), ("paid", 1))
        self.assertEqual(self.hook(self.paid("pay_2")).content, b"needs manual review")        # more than is due

    def test_bad_signature_failed_payment_and_unknown_invoice_record_nothing(self):
        self.assertEqual(self.hook(self.paid(), secret="wrong").status_code, 400)
        self.assertEqual(self.hook({"event": "payment.failed", "payload": {"payment": {"entity": {"id": "pay_x"}}}}).content, b"noted")
        self.assertEqual(self.hook(self.paid(number="GWX-0000-000")).content, b"ignored")
        self.assertFalse(InvoicePayment.objects.exists() or LedgerEntry.objects.exists())

    def test_payment_link_request_and_failure(self):
        url = reverse("platform:invoice_payment_link", args=[self.invoice.pk])
        with mock.patch.dict(os.environ, ENV), mock.patch("tenancy.payment_links.requests.post") as post:
            post.return_value.json.return_value = {"short_url": "https://rzp.io/i/test"}
            self.client.post(url)
            body = post.call_args.kwargs["json"]
            self.assertEqual((body["amount"], body["currency"], body["notes"]), (50000, "INR", {"growwex_invoice": "GWX-2026-901"}))
        import requests
        with mock.patch.dict(os.environ, ENV), mock.patch("tenancy.payment_links.requests.post", side_effect=requests.Timeout):
            r = self.client.post(url, follow=True)
        self.assertContains(r, "could not create the link")
        self.assertFalse(InvoicePayment.objects.exists())

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_invoice_and_receipt_email_with_pdf(self):
        url = reverse("platform:invoice_email", args=[self.invoice.pk])
        r = self.client.post(url, follow=True)                     # locmem counts as "not configured"
        self.assertContains(r, "Nothing was sent")
        self.assertEqual(len(mail.outbox), 0)
        payment = InvoicePayment.objects.create(invoice=self.invoice, amount=Decimal("100"), method="upi")
        with mock.patch("tenancy.invoices.email_is_configured", return_value=True):
            self.client.post(url)
            self.client.post(reverse("platform:invoice_receipt_email", args=[self.invoice.pk, payment.pk]))
        self.assertEqual([m.to for m in mail.outbox], [["pay@example.com"]] * 2)
        self.assertEqual(mail.outbox[0].attachments[0][0], "GWX-2026-901.pdf")
        self.assertTrue(mail.outbox[0].attachments[0][1].startswith(b"%PDF"))
        self.assertIn(payment.receipt_number, mail.outbox[1].body)


class PreflightTests(TestCase):
    def test_it_blocks_an_unconfigured_environment_and_never_prints_values(self):
        out = StringIO()
        with override_settings(N8N_LEAD_WEBHOOK_KEY="SUPER-SECRET-VALUE"), self.assertRaises(SystemExit):
            call_command("preflight", stdout=out)
        self.assertIn("BLOCK  e-mail", out.getvalue())
        self.assertNotIn("SUPER-SECRET-VALUE", out.getvalue())


class FreshInstallTests(TestCase):
    def test_promoting_the_first_superuser_also_gives_it_an_organisation(self):
        from .models import Organization, OrganizationMembership
        Organization.objects.get_or_create(slug="growwex", defaults={"name": "Growwex", "lead_prefix": "KM"})
        PlatformOwner.objects.all().delete()
        user = User.objects.create_user("first", password="x-Long-pass-91", is_superuser=True)
        OrganizationMembership.objects.filter(user=user).delete()
        for _ in range(2):
            call_command("promote_platform_owner", "first", stdout=StringIO())
        member = OrganizationMembership.objects.get(user=user)
        self.assertEqual((member.organization.slug, member.org_role), ("growwex", "admin"))


class NewOrganisationCanWorkTests(TestCase):
    def test_wizard_organisation_has_a_requirement_list_and_can_create_leads(self):
        from crm.forms import LeadForm
        from crm.models import DocumentType, Requirement

        from .context import organization_context
        from .models import Package
        from .services import create_organization

        request = mock.Mock(user=User.objects.create_user("maker", password="x-Long-pass-91"), META={}, headers={}, organization=None)
        with mock.patch("tenancy.services.platform_audit"):
            out = create_organization(request, {"name": "Fresh Co", "slug": "fresh-co", "lead_prefix": "FC", "package": Package.objects.first(),
                                                "start_date": timezone.localdate(), "sub_status": "trial", "duration_days": 7, "user_limit": 5,
                                                "admin_username": "freshadmin", "admin_email": "f@example.com", "admin_first_name": "F"})
        with organization_context(out["org"]):
            home_loan = Requirement.objects.get(name="Home Loan")
            self.assertEqual(DocumentType.objects.count(), 7)
            form = LeadForm({"form_date": timezone.localdate().strftime("%d/%m/%Y"), "customer_name": "A", "contact_number": "9000000000",
                             "work_profile": "x", "income": "1", "requirement_ref": str(home_loan.pk), "loan_amount": "100",
                             "bank_calling": "x", "status": "new", "reference_by_name": "r", "assigned_to_name": "a"}, is_admin=False)
            self.assertTrue(form.is_valid(), form.errors)
        call_command("seed_org_catalog", "--apply", stdout=StringIO())          # second run adds nothing
        with organization_context(out["org"]):
            self.assertEqual(DocumentType.objects.count(), 7)
