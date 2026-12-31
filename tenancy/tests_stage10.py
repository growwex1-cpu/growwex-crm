"""Stage 10: invoices, calling-device tokens, invitations, security headers."""
import json
import re
from datetime import timedelta
from decimal import Decimal
from io import BytesIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader

from crm.models import CallDevice, hash_token

from . import invoices, security
from .context import organization_context
from .invoice_pdf import amount_in_words, inr
from .models import (BillingProfile, Invitation, Invoice, InvoiceCustomer, InvoicePayment, Organization, OrganizationMembership,
                     OrganizationSubscription, Package, PlatformOwner)
from .services import create_org_admin

User = get_user_model()
PW = "Str0ng-pass-word!91"
BASE = dict(ATTENDANCE_ENFORCED=False, ORG_ADMIN_MFA_REQUIRED=False, PLATFORM_OWNER_MFA_REQUIRED=False, AUTH_THROTTLE_ENABLED=False)


def fresh(client):
    s = client.session
    s[security.SESSION_REAUTH_AT] = security.now()
    s.save()


@override_settings(**BASE)
class InvoiceTests(TestCase):
    def setUp(self):
        PlatformOwner.objects.all().delete()
        self.owner = User.objects.create_user("boss", password=PW, is_superuser=True)
        PlatformOwner.objects.create(user=self.owner)
        self.customer = InvoiceCustomer.objects.create(name="Demo Traders", email="a@example.com", address="Sample Street")
        self.client.force_login(self.owner)
        fresh(self.client)

    def data(self, rows=None, **over):
        rows = rows or [("CRM subscription", "29999", "1", "1000"), ("Feature work", "5000", "1", "0")]
        d = {"customer": self.customer.pk, "invoice_type": "new", "issue_date": "2027-01-05", "due_date": "2027-01-12", "notes": "",
             "items-TOTAL_FORMS": len(rows), "items-INITIAL_FORMS": 0, "items-MIN_NUM_FORMS": 1, "items-MAX_NUM_FORMS": 50}
        for i, (desc, price, qty, disc) in enumerate(rows):
            d.update({f"items-{i}-description": desc, f"items-{i}-unit_price": price, f"items-{i}-quantity": qty, f"items-{i}-discount": disc})
        d.update(over)
        return d

    def make(self, **over):
        r = self.client.post(reverse("platform:invoice_new"), self.data(**over))
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        return Invoice.objects.latest("pk")

    def test_totals_match_the_owner_sample_and_browser_totals_are_ignored(self):
        inv = self.make(total="1", subtotal="1")
        self.assertEqual((inv.subtotal, inv.discount_total, inv.tax_amount, inv.total),
                         (Decimal("34999.00"), Decimal("1000.00"), Decimal("0.00"), Decimal("33999.00")))
        self.assertEqual(amount_in_words(inv.total), "Rupees Thirty Three Thousand Nine Hundred Ninety Nine Only")
        self.assertEqual(inr(Decimal("1234567.5")), "\u20b912,34,567.50")

    def test_no_gst_by_default_and_registration_needs_a_gstin(self):
        self.assertFalse(invoices.profile().gst_registered)
        form = invoices.ProfileForm({"business_name": "Growwex", "number_prefix": "GWX", "gst_registered": "on", "gst_rate": "18"},
                                    instance=invoices.profile())
        self.assertFalse(form.is_valid())
        self.assertIn("gstin", form.errors)
        BillingProfile.objects.filter(pk=1).update(gst_registered=True, gstin="08ABCDE1234F1Z5", gst_rate=18)
        inv = self.make(rows=[("x", "100", "1", "0")])
        self.assertEqual((inv.tax_amount, inv.total), (Decimal("18.00"), Decimal("118.00")))

    def test_numbers_are_unique_and_never_reused(self):
        first, second = self.make(), self.make()
        self.assertEqual((first.number, second.number), ("GWX-2027-001", "GWX-2027-002"))
        self.client.post(reverse("platform:invoice_delete", args=[second.pk]))
        self.assertEqual(self.make().number, "GWX-2027-003")

    def test_invalid_input_saves_nothing(self):
        for over in ({"due_date": "2027-01-01"}, {"rows": [("x", "100", "0", "0")]}, {"rows": [("x", "100", "1", "500")]}, {"rows": [("x", "-1", "1", "0")]}):
            r = self.client.post(reverse("platform:invoice_new"), self.data(**over))
            self.assertEqual(r.status_code, 200, over)
        self.assertFalse(Invoice.objects.exists())

    def test_edit_keeps_number_and_recalculates(self):
        inv = self.make()
        d = self.data(rows=[("changed", "200", "2", "0")], **{"items-INITIAL_FORMS": 2, "items-TOTAL_FORMS": 3})
        d.update({"items-0-DELETE": "on", "items-1-DELETE": "on", "items-2-description": "changed", "items-2-unit_price": "200",
                  "items-2-quantity": "2", "items-2-discount": "0"})
        for i in (0, 1):
            d.update({f"items-{i}-description": "old", f"items-{i}-unit_price": "1", f"items-{i}-quantity": "1", f"items-{i}-discount": "0"})
        self.assertEqual(self.client.post(reverse("platform:invoice_edit", args=[inv.pk]), d).status_code, 302)
        inv.refresh_from_db()
        self.assertEqual((inv.number, inv.total, inv.items.count()), ("GWX-2027-001", Decimal("400.00"), 1))

    def test_payments_statuses_reversal_and_protected_delete(self):
        inv = self.make()
        Invoice.objects.filter(pk=inv.pk).update(due_date=timezone.localdate() + timedelta(days=3))
        pay = lambda amount: self.client.post(reverse("platform:invoice_payment_add", args=[inv.pk]),
                                              {"amount": amount, "paid_on": "2027-01-06", "method": "upi", "reference": "T1"})
        state = lambda: Invoice.objects.get(pk=inv.pk).status
        self.assertEqual(state(), "unpaid")
        pay("15000")
        self.assertEqual(state(), "partial")
        pay("999999")                                               # more than the balance: refused
        self.assertEqual(InvoicePayment.objects.count(), 1)
        pay("18999")
        self.assertEqual(state(), "paid")
        self.client.post(reverse("platform:invoice_delete", args=[inv.pk]))
        self.assertTrue(Invoice.objects.filter(pk=inv.pk, cancelled_at__isnull=True).exists())
        for p in InvoicePayment.objects.all():
            self.client.post(reverse("platform:invoice_payment_reverse", args=[inv.pk, p.pk]))
        Invoice.objects.filter(pk=inv.pk).update(due_date=timezone.localdate() - timedelta(days=1))
        self.assertEqual(state(), "overdue")
        self.client.post(reverse("platform:invoice_delete", args=[inv.pk]))
        self.assertEqual(state(), "cancelled")                      # had receipts: kept, not deleted

    def test_search_filter_customer_history_and_paging(self):
        for _ in range(12):
            self.make()
        r = self.client.get(reverse("platform:invoices"))
        self.assertEqual(len(r.context["page"]), 10)
        self.assertEqual(len(self.client.get(reverse("platform:invoices") + "?q=2027-007").context["page"]), 1)
        self.assertEqual(len(self.client.get(reverse("platform:invoices") + f"?customer={self.customer.pk}&page=2").context["page"]), 2)
        self.assertEqual(len(self.client.get(reverse("platform:invoices") + "?status=paid").context["page"]), 0)

    def test_pdf_has_the_template_content(self):
        inv = self.make()
        r = self.client.get(reverse("platform:invoice_pdf", args=[inv.pk]))
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/pdf"))
        self.assertIn("attachment", r["Content-Disposition"])
        pages = PdfReader(BytesIO(r.content)).pages
        text = pages[0].extract_text()
        self.assertEqual(len(pages), 1)
        for part in (inv.number, "Demo Traders", "not registered under GST", "33,999.00", "Authorized Signatory", "________"):
            self.assertIn(part, text)
        self.assertNotIn("GSTIN", text)

    def test_long_invoice_paginates_and_hostile_text_is_escaped(self):
        inv = self.make(rows=[("<b>& <para>", "10", "1", "0")] * 45)
        pages = PdfReader(BytesIO(self.client.get(reverse("platform:invoice_pdf", args=[inv.pk])).content)).pages
        self.assertGreater(len(pages), 1)
        self.assertIn("<b>&", pages[0].extract_text())

    def test_only_the_super_admin_and_sensitive_posts_need_step_up(self):
        inv = self.make()
        org_admin, _ = create_org_admin(Organization.objects.first(), "orgboss", "o@example.com", "O")
        names = [("invoices", []), ("invoice_new", []), ("invoice_detail", [inv.pk]), ("invoice_pdf", [inv.pk]),
                 ("invoice_customers", []), ("invoice_settings", [])]
        other = Client()
        other.force_login(org_admin)
        for name, args in names:
            self.assertEqual(other.get(reverse(f"platform:{name}", args=args)).status_code, 403, name)
            self.assertNotEqual(Client().get(reverse(f"platform:{name}", args=args)).status_code, 200, name)
        session = self.client.session
        session[security.SESSION_REAUTH_AT] = security.now() - 3600
        session.save()
        r = self.client.post(reverse("platform:invoice_delete", args=[inv.pk]))
        self.assertIn(reverse("platform:reauth"), r["Location"])
        self.assertTrue(Invoice.objects.filter(pk=inv.pk).exists())

    def test_idle_super_admin_session_is_signed_out(self):
        self.client.get(reverse("platform:invoices"))
        session = self.client.session
        session[security.SESSION_LAST_SEEN] = security.now() - 24 * 3600
        session.save()
        self.assertNotEqual(self.client.get(reverse("platform:invoices")).status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)


@override_settings(**BASE)
class CallingDeviceTokenTests(TestCase):
    tenancy_no_default_org = True          # phones call with no session and no organisation, exactly like production

    def setUp(self):
        cache.clear()
        org = Organization.objects.create(name="Phone Org", slug="phone-org", lead_prefix="PO")
        self.admin, _ = create_org_admin(org, "orgboss", "o@example.com", "O")
        with organization_context(org):
            self.device = CallDevice.objects.create(staff=self.admin, label="Phone")
            self.device.start_pairing()
            self.token = self.device.complete_pairing("android-1")

    def sync(self, token):
        return Client().post(reverse("api_calling_sync"), json.dumps({"calls": []}), content_type="application/json",
                             HTTP_AUTHORIZATION=f"Bearer {token}").status_code

    def rotate(self, token):
        return Client().post(reverse("api_calling_rotate"), HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_revoked_token_is_refused_and_cannot_be_re_enabled(self):
        self.assertNotEqual(self.sync(self.token), 401)
        perms = mock.patch("crm.rbac.effective_codenames", return_value={"calling_devices_manage"})
        perms.start()
        self.addCleanup(perms.stop)
        c = Client()
        c.force_login(self.admin)
        self.assertRedirects(c.post(reverse("calling_device_revoke", args=[self.device.pk])), reverse("calling_devices"), fetch_redirect_response=False)
        self.assertEqual(self.sync(self.token), 401)
        c.post(reverse("calling_device_toggle", args=[self.device.pk]))
        self.assertEqual(self.sync(self.token), 401)

    def test_expiry_and_rotation(self):
        r = self.rotate(self.token)
        self.assertEqual(r.status_code, 201)
        new = r.json()["token"]
        self.assertNotEqual(self.sync(new), 401)
        self.assertNotEqual(self.sync(self.token), 401)             # 10 minute grace for a lost answer
        self.assertEqual(self.rotate(self.token).status_code, 401)  # but the old one cannot rotate again
        CallDevice.all_orgs.update(previous_valid_until=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.sync(self.token), 401)
        CallDevice.all_orgs.update(token_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.sync(new), 401)

    @override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
    def test_wrong_pairing_codes_are_limited(self):
        post = lambda: Client().post(reverse("api_calling_pair"), json.dumps({"pairing_code": "000000", "device_id": "x"}),
                                     content_type="application/json").status_code
        self.assertEqual({post() for _ in range(20)}, {404})
        self.assertEqual(post(), 429)


@override_settings(**BASE)
class InvitationTests(TestCase):
    tenancy_no_default_org = True

    def setUp(self):
        self.org = Organization.objects.create(name="Invite Org", slug="invite-org", lead_prefix="IO")
        OrganizationSubscription.objects.create(organization=self.org, package=Package.objects.first(), user_limit=3, start_date=timezone.localdate())
        self.admin, _ = create_org_admin(self.org, "boss2", "b2@example.com", "B")

    def invite(self, email="new@example.com"):
        c = Client()
        c.force_login(self.admin)
        r = c.post(reverse("orgadmin:invitations"), {"email": email})
        link = r.context["link"]
        return re.search(r"/invite/[^/]+/", link).group(0) if link else None

    def accept(self, link, **over):
        data = {"first_name": "Nisha", "password1": PW, "password2": PW, "role": "admin", "organization": 1}
        data.update(over)
        return Client().post(link, data)

    def test_accept_creates_staff_in_that_organisation_only_once(self):
        link = self.invite()
        self.assertNotIn(link.split("/")[2], str(list(Invitation.objects.values())))       # only the hash is stored
        self.assertEqual(self.accept(link).status_code, 302)
        user = User.objects.get(username="new@example.com")
        member = OrganizationMembership.objects.get(user=user)
        self.assertEqual((member.organization_id, member.org_role, user.is_superuser), (self.org.pk, "member", False))
        self.assertContains(self.accept(link), "Invitation not valid")
        self.assertEqual(User.objects.filter(username="new@example.com").count(), 1)

    def test_expired_revoked_wrong_and_full_are_refused(self):
        link = self.invite()
        Invitation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertContains(self.accept(link), "Invitation not valid")
        link = self.invite()
        Invitation.objects.update(revoked_at=timezone.now())
        self.assertContains(self.accept(link), "Invitation not valid")
        self.assertContains(Client().get("/invite/" + "z" * 43 + "/"), "Invitation not valid")
        link = self.invite()
        OrganizationSubscription.objects.update(user_limit=1)
        self.assertContains(self.accept(link), "no free user seat")
        self.assertFalse(User.objects.filter(username="new@example.com").exists())

    def test_weak_password_refused_and_staff_cannot_invite(self):
        link = self.invite()
        self.assertEqual(self.accept(link, password1="123", password2="123").status_code, 200)
        self.accept(link)
        staff = Client()
        staff.force_login(User.objects.get(username="new@example.com"))
        self.assertEqual(staff.post(reverse("orgadmin:invitations"), {"email": "x@example.com"}).status_code, 404)

    def test_public_sign_up_stays_closed(self):
        self.assertRedirects(Client().get(reverse("register")), reverse("login"), fetch_redirect_response=False)


@override_settings(**BASE)
class SecurityHeaderTests(TestCase):
    def test_report_only_by_default_enforce_and_off(self):
        r = self.client.get(reverse("login"))
        self.assertIn("script-src 'self' 'nonce-", r["Content-Security-Policy-Report-Only"])
        with override_settings(CSP_MODE="enforce", CSP_EXTRA="connect-src https://api.example.com; frame-ancestors *"):
            policy = self.client.get(reverse("login"))["Content-Security-Policy"]
            self.assertIn("connect-src 'self' https://api.example.com", policy)
            self.assertIn("frame-ancestors 'none'", policy)
            self.assertNotIn("unsafe-inline'; style", policy)
        with override_settings(CSP_MODE="off"):
            self.assertFalse(self.client.get(reverse("login")).has_header("Content-Security-Policy"))

    def test_hsts_is_sent_over_https_when_configured(self):
        with override_settings(SECURE_HSTS_SECONDS=3600, SECURE_HSTS_INCLUDE_SUBDOMAINS=True):
            self.assertEqual(self.client.get(reverse("login"), secure=True)["Strict-Transport-Security"], "max-age=3600; includeSubDomains")

    def test_hosts_and_origins_come_from_the_environment(self):
        import os, subprocess, sys
        env = {**os.environ, "DJANGO_SECRET_KEY": "x" * 50, "ALLOWED_HOSTS": "crm.example.com, b.example.com",
               "CSRF_TRUSTED_ORIGINS": "https://crm.example.com", "DJANGO_SETTINGS_MODULE": "kota_money.settings"}
        env.pop("RENDER_EXTERNAL_HOSTNAME", None)
        env.pop("DEBUG", None)
        out = subprocess.run([sys.executable, "-c", "from django.conf import settings as s; print(s.ALLOWED_HOSTS, s.CSRF_TRUSTED_ORIGINS, s.SESSION_COOKIE_SECURE)"],
                             env=env, capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "['crm.example.com', 'b.example.com'] ['https://crm.example.com'] True", out.stderr[-500:])
