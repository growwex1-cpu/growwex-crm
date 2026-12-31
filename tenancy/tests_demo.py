from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from .models import DemoRequest, Organization
from .services import create_org_admin

DATA = dict(full_name="Asha Rao", company="Rao Realty", email="asha@example.com", mobile="+91 98765 43210", city="Kota",
            category="Real estate", employees=5, monthly_leads=100, requirements="Lead follow-up")


@override_settings(SECURE_SSL_REDIRECT=False)
class DemoFlow(TestCase):
    def test_submit_validates_and_blocks_duplicates(self):
        url = reverse("request_demo")
        self.client.post(url, {**DATA, "mobile": "123"})
        self.assertEqual(DemoRequest.objects.count(), 0)
        self.assertContains(self.client.post(url, DATA), "DR-")
        self.client.post(url, DATA)
        self.assertEqual(DemoRequest.objects.count(), 1)

    def test_org_admin_is_locked_out(self):
        self.client.post(reverse("request_demo"), DATA)
        user, _ = create_org_admin(Organization.objects.first(), "boss", "b@example.com", "Boss")
        self.client.force_login(user)
        pk = DemoRequest.objects.get().pk
        for r in (self.client.get("/platform/demo-requests/"), self.client.post(f"/platform/demo-requests/{pk}/approve/"),
                  self.client.get("/ops/"), self.client.post("/ops/")):
            self.assertIn(r.status_code, (302, 403, 404))
        self.assertEqual(DemoRequest.objects.get().status, "pending")
