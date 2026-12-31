from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from .coupons import redeem
from .models import Coupon, Organization, OrganizationMembership, Package, PlanPrice


class CouponTests(TestCase):
    def setUp(self):
        pkg = Package.objects.create(code="t", name="T")
        self.price = PlanPrice.objects.create(package=pkg, name="P", price=1000, months=12)
        self.a = Organization.objects.create(name="A", slug="a", lead_prefix="AA", org_code="A1")
        self.b = Organization.objects.create(name="B", slug="b", lead_prefix="BB", org_code="B1")
        self.c = Coupon.objects.create(code="X", kind="percent", value=10, max_uses=1)

    def test_discount_and_limit(self):
        self.assertEqual(redeem(self.c.pk, self.a, self.price).final_amount, 900)
        with self.assertRaises(ValidationError):
            redeem(self.c.pk, self.b, self.price)

    def test_anonymous_blocked(self):
        self.assertNotEqual(self.client.get(reverse("platform:coupons")).status_code, 200)
