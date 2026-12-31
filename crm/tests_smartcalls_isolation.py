"""Phase 3 cross-organisation isolation: two real organisations, same phone number in both, real HTTP, enforce mode."""
import json
import tempfile
import time

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from crm.models import CallDevice, CallRecord, CallRecording, CallSummary, Lead, RecordingConsent
from crm.settings_store import set_setting
from crm.smartcalls import recordings
from tenancy.context import organization_context
from tenancy.tests_isolation import make_admin, make_org

AUDIO = b"\x00\x00\x00\x18ftypmp42" + b"\x02" * 300
SHARED = "9876500000"


def mk_lead(staff, name):
    return Lead.objects.create(customer_name=name, contact_number=SHARED, work_profile="x", income="1", requirement=f"{name} loan",
                               loan_amount=1, bank_calling="x", assigned_to=staff)


def mk_device(org, staff, tag):
    with organization_context(org):
        d = CallDevice.objects.create(staff=staff, label=tag)
        d.start_pairing()
        return d, d.complete_pairing(f"dev-{tag}")


@override_settings(TENANCY_MODE="enforce", ATTENDANCE_ENFORCED=False, RECORDING_ENCRYPTION_KEYS=Fernet.generate_key().decode())
class SmartCallIsolation(TestCase):
    tenancy_no_default_org = True

    @classmethod
    def setUpTestData(cls):
        cls.a, cls.b = make_org("Org A", "org-a", "AA"), make_org("Org B", "org-b", "BB")
        cls.sa, cls.sb = make_admin(cls.a, "alice"), make_admin(cls.b, "bob")
        cls.dev_a, cls.tok_a = mk_device(cls.a, cls.sa, "a")
        cls.dev_b, cls.tok_b = mk_device(cls.b, cls.sb, "b")
        with organization_context(cls.a):
            cls.lead_a = mk_lead(cls.sa, "Alpha Customer")
            set_setting("call_recording_enabled", True)
        with organization_context(cls.b):
            cls.lead_b = mk_lead(cls.sb, "Beta Customer")

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        o = override_settings(TENANT_FILES_ROOT=self._tmp.name)
        o.enable()
        self.addCleanup(o.disable)

    def get(self, name, token, params=None, **kw):
        return Client().get(reverse(name, kwargs=kw or None), params or {}, HTTP_AUTHORIZATION=f"Bearer {token}")

    def test_same_number_resolves_only_inside_the_devices_own_organisation(self):
        ja = self.get("api_calling_v3_lookup", self.tok_a, {"phone": SHARED}).json()
        jb = self.get("api_calling_v3_lookup", self.tok_b, {"phone": SHARED}).json()
        self.assertEqual((ja["name"], jb["name"]), ("Alpha Customer", "Beta Customer"))
        self.assertNotIn("Beta", json.dumps(ja))
        self.assertNotIn("Alpha", json.dumps(jb))

    def test_org_b_device_cannot_read_org_a_call_or_recording_metadata(self):
        with organization_context(self.a):
            call = CallRecord.objects.create(staff=self.sa, lead=self.lead_a, phone_number=SHARED, phone_normalized=SHARED,
                                             direction="outgoing", status="answered", started_at=timezone.now(), external_call_id="a:1")
            consent = RecordingConsent.objects.create(staff=self.sa, granted=True, disclosure_version="v")
            rec, _ = recordings.store(call=call, staff=self.sa, consent=consent, data=AUDIO, sha256_claimed="", mime="audio/mp4",
                                      duration=5, source="oem_dialer", customer_informed=True)
            CallSummary.objects.create(call=call, generated_text="secret alpha summary")
        self.assertEqual(self.get("api_calling_v3_recording_meta", self.tok_b, recording_id=rec.pk).status_code, 404)
        self.assertEqual(self.get("api_calling_v3_call_status", self.tok_b, {"external_call_id": "a:1"}).status_code, 404)
        self.assertEqual(self.get("api_calling_v3_recording_meta", self.tok_a, recording_id=rec.pk).status_code, 200)
        ok = self.get("api_calling_v3_call_status", self.tok_a, {"external_call_id": "a:1"}).json()
        self.assertEqual(ok["summary"]["text"], "secret alpha summary")

    def test_org_b_user_cannot_play_or_see_org_a_recording(self):
        with organization_context(self.a):
            call = CallRecord.objects.create(staff=self.sa, lead=self.lead_a, phone_number=SHARED, phone_normalized=SHARED,
                                             direction="outgoing", status="answered", started_at=timezone.now(), external_call_id="a:2")
            consent = RecordingConsent.objects.create(staff=self.sa, granted=True, disclosure_version="v")
            rec, _ = recordings.store(call=call, staff=self.sa, consent=consent, data=AUDIO, sha256_claimed="", mime="audio/mp4",
                                      duration=5, source="oem_dialer", customer_informed=True)
        c = Client()
        c.force_login(self.sb)
        self.assertEqual(c.get(reverse("call_recording_audio", args=[rec.pk])).status_code, 404)
        self.assertEqual(c.get(reverse("call_transcript", args=[call.pk])).status_code, 404)
        self.assertEqual(c.get(reverse("lead_call_history", args=[self.lead_a.pk])).status_code, 404)
        self.assertEqual(c.post(reverse("call_recording_delete", args=[rec.pk])).status_code, 404)
        self.assertEqual(c.post(reverse("smartcall_attempt", args=["lead", self.lead_a.pk]), {"channel": "call"}).status_code, 404)
        a = Client()
        a.force_login(self.sa)
        self.assertEqual(a.get(reverse("call_recording_audio", args=[rec.pk])).content, AUDIO)

    def test_recording_object_lives_under_its_own_organisation_prefix(self):
        with organization_context(self.a):
            call = CallRecord.objects.create(staff=self.sa, lead=self.lead_a, phone_number=SHARED, phone_normalized=SHARED,
                                             direction="outgoing", status="answered", started_at=timezone.now(), external_call_id="a:3")
            consent = RecordingConsent.objects.create(staff=self.sa, granted=True, disclosure_version="v")
            rec, _ = recordings.store(call=call, staff=self.sa, consent=consent, data=AUDIO, sha256_claimed="", mime="audio/mp4",
                                      duration=5, source="oem_dialer", customer_informed=True)
        self.assertIn(str(self.a.pk), rec.storage_key.split("/")[0] + rec.storage_key)
        from tenancy import storage
        with self.assertRaises(Exception):
            storage.open_file(self.b.pk, rec.storage_key)     # another org's id can never open this key
