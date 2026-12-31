from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from .models import Organization, Package, PlanPrice, PlatformOwner
from .services import create_org_admin


@override_settings(SECURE_SSL_REDIRECT=False)
class Pricing(TestCase):
    def test_owner_only_create_copy_archive(self):
        data = dict(package=Package.objects.first().pk, name="Growth", price="29999", months=12, bonus_months=6, renewal_price="7999")
        admin, _ = create_org_admin(Organization.objects.first(), "boss", "b@example.com", "Boss")
        self.client.force_login(admin)
        self.assertEqual(self.client.post("/platform/pricing/", data).status_code, 403)
        owner = get_user_model().objects.create_user("own", password="pw", is_superuser=True)
        PlatformOwner.objects.all().delete()
        PlatformOwner.objects.create(user=owner)
        self.client.force_login(owner)
        session = self.client.session          # step-up: pricing changes need a recent re-confirmation
        session["gwx.owner.reauth_at"] = __import__("time").time()
        session.save()
        r = self.client.post("/platform/pricing/", data, follow=True)
        p = PlanPrice.objects.get()
        self.assertContains(self.client.get(f"/platform/pricing/?copy={p.pk}", follow=True), "29999")
        self.client.post(f"/platform/pricing/{p.pk}/toggle/", follow=True)
        p.refresh_from_db()
        self.assertFalse(p.is_active)
