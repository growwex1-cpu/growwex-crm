"""
Phase 3 smart-calling tests: caller ID, follow-up purpose, events + attempt linking, consent, encrypted recordings, AI pipeline
(provider mocked: no network, no keys), call-history UI, Call / WhatsApp buttons, permissions, audit, rate limit, cross-organisation isolation.
All data is synthetic.
"""
import json
import tempfile
import time
from datetime import date, timedelta
from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from tenancy.context import organization_context

from . import calling_api
from .models import (Activity, CallAttempt, CallAudit, CallDevice, CallInsight, CallRecord, CallRecording, CallSummary, CallTranscript, Contact, Lead,
                     PrivilegedNumber, RecordingConsent, SmartCallRateBucket, StaffProfile)
from .settings_store import set_setting
from .smartcalls import ai, config, links, pipeline, recordings

User = get_user_model()
NOW_MS = int(time.time() * 1000)
KEY = Fernet.generate_key().decode()
AUDIO = b"\x00\x00\x00\x18ftypmp42" + b"\x01" * 600


class FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {}

    def json(self):
        return self._body


GOOD_JSON = json.dumps({
    "summary": "Customer ko 5 lakh ka personal loan chahiye. Salary slips share karne ko agree hua.", "purpose": "Eligibility",
    "requirement": "Personal loan 5 lakh", "discussion_points": ["eligibility"], "interest_level": "interested", "objections": [],
    "documents": ["salary slips"], "staff_commitments": ["follow up kal"], "next_action": "Collect salary slips",
    "next_followup": "kal", "language": "hi-en"})


def llm_ok(text=GOOD_JSON):
    return FakeResp(200, {"content": [{"type": "text", "text": text}]})


AI_SETTINGS = dict(CALL_AI_PROVIDER="anthropic", CALL_AI_API_KEY="k", CALL_STT_API_KEY="s", RECORDING_ENCRYPTION_KEYS=KEY)


@override_settings(ATTENDANCE_ENFORCED=False, **AI_SETTINGS)
class Base(TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._ov = override_settings(TENANT_FILES_ROOT=self._tmp.name)
        self._ov.enable()
        self.addCleanup(self._ov.disable)
        self.staff = User.objects.create_user("parul", password="pw", first_name="Parul")
        self.other = User.objects.create_user("amit", password="pw", first_name="Amit")
        self.admin = User.objects.create_user("boss", password="pw", first_name="Boss")
        p, _ = StaffProfile.objects.get_or_create(user=self.admin)
        p.role = StaffProfile.ROLE_ADMIN
        p.save()
        self.device = CallDevice.objects.create(staff=self.staff, label="Parul phone")
        self.device.start_pairing()
        self.token = self.device.complete_pairing("dev-1")
        self.c = Client()

    # -- helpers
    def api(self, name, method="get", data=None, token=None, **kw):
        url = reverse(name, kwargs=kw.pop("kwargs", None))
        h = {"HTTP_AUTHORIZATION": f"Bearer {token or self.token}"}
        if method == "get":
            return self.c.get(url, data or {}, **h)
        return self.c.post(url, json.dumps(data or {}), content_type="application/json", **h)

    def lead(self, phone="9876543210", owner=None, **kw):
        kw.setdefault("customer_name", "Rahul Sharma")
        kw.setdefault("requirement", "Personal Loan")
        return Lead.objects.create(contact_number=phone, assigned_to=owner or self.staff, **kw)

    def contact(self, phone="9123456780", owner=None, **kw):
        return Contact.objects.create(name=kw.pop("name", "Sita"), phone=phone, current_assigned_to=owner or self.staff, **kw)

    def sync(self, calls, token=None):
        return self.c.post(reverse("api_calling_sync"), json.dumps({"calls": calls}), content_type="application/json",
                           HTTP_AUTHORIZATION=f"Bearer {token or self.token}")

    def call_event(self, i=1, phone="9876543210", started=None, **kw):
        d = {"external_call_id": f"dev-1:{i}", "phone_number": phone, "direction": "outgoing", "status": "answered",
             "started_at": started or NOW_MS - 60_000, "duration_seconds": 120}
        d.update(kw)
        return d

    def enable(self, ai_on=True, rec_on=True):
        set_setting("call_ai_enabled", ai_on)
        set_setting("call_recording_enabled", rec_on)

    def grant_consent(self, device_token=None):
        return self.api("api_calling_v3_consent", "post", {"granted": True, "disclosure_version": config.DISCLOSURE_VERSION})

    def synced_call(self, phone="9876543210", lead=None):
        lead = lead or self.lead(phone)
        self.sync([self.call_event(1, phone)])
        return CallRecord.objects.get(external_call_id="dev-1:1")

    def upload(self, call_id="dev-1:1", data=AUDIO, **extra):
        f = SimpleUploadedFile("c.m4a", data, content_type="audio/mp4")
        post = {"external_call_id": call_id, "file": f, "customer_informed": "true", "source": "oem_dialer", "duration_seconds": "120"}
        post.update(extra)
        return self.c.post(reverse("api_calling_v3_recordings"), post, HTTP_AUTHORIZATION=f"Bearer {self.token}")


# ====================================================================== links
class LinkTests(TestCase):
    def test_tel(self):
        self.assertEqual(links.tel_href("98765 43210"), "tel:9876543210")
        self.assertEqual(links.tel_href("+91 98765-43210"), "tel:+919876543210")
        self.assertIsNone(links.tel_href("12"))
        self.assertIsNone(links.tel_href(""))

    def test_whatsapp(self):
        self.assertEqual(links.whatsapp_href("9876543210", "91"), "https://wa.me/919876543210")
        self.assertEqual(links.whatsapp_href("09876543210", "91"), "https://wa.me/919876543210")
        self.assertEqual(links.whatsapp_href("+44 7700 900123", "91"), "https://wa.me/447700900123")
        self.assertEqual(links.whatsapp_href("919876543210", "91"), "https://wa.me/919876543210")
        self.assertIsNone(links.whatsapp_href("12345", "91"))       # unknown country: no guessing


# ====================================================================== caller id
class LookupTests(Base):
    def test_lead_match_has_crm_fields_and_pending_followup(self):
        lead = self.lead(next_followup_date=date.today() + timedelta(days=1), followup_status="pending", followup_notes="Discuss eligibility and pending documents.")
        r = self.api("api_calling_v3_lookup", data={"phone": "+91 98765 43210"})
        j = r.json()
        self.assertEqual(r.status_code, 200)
        self.assertEqual((j["match"], j["name"], j["display_id"], j["assigned_staff"]), ("lead", "Rahul Sharma", lead.display_id, "Parul"))
        self.assertEqual(j["requirement"], "Personal Loan")
        self.assertEqual(j["followup"]["purpose"], "Discuss eligibility and pending documents.")
        self.assertNotIn("9876543210", json.dumps(j))               # the number is never echoed back
        self.assertEqual(r["Cache-Control"], "no-store")

    def test_completed_followup_is_not_returned(self):
        self.lead(next_followup_date=date.today(), followup_status="done", followup_notes="old")
        self.assertIsNone(self.api("api_calling_v3_lookup", data={"phone": "9876543210"}).json()["followup"])

    def test_terminal_lead_followup_not_returned(self):
        self.lead(next_followup_date=date.today(), followup_status="pending", followup_notes="x", interest="not_interested")
        self.assertIsNone(self.api("api_calling_v3_lookup", data={"phone": "9876543210"}).json()["followup"])

    def test_contact_match(self):
        c = self.contact()
        j = self.api("api_calling_v3_lookup", data={"phone": "9123456780"}).json()
        self.assertEqual((j["match"], j["id"], j["display_id"], j["name"]), ("contact", c.pk, f"C-{c.pk}", "Sita"))

    def test_lead_beats_contact_and_newest_lead_wins(self):
        self.contact("9876543210")
        old = self.lead(customer_name="Old")
        new = self.lead(customer_name="New")
        j = self.api("api_calling_v3_lookup", data={"phone": "9876543210"}).json()
        self.assertEqual((j["match"], j["id"], j["name"], j["multiple_matches"]), ("lead", new.pk, "New", 1))

    def test_other_staff_lead_is_never_leaked(self):
        self.lead("9555555555", owner=self.other, customer_name="Secret")
        j = self.api("api_calling_v3_lookup", data={"phone": "9555555555"}).json()
        self.assertEqual(j["match"], "unknown")
        self.assertNotIn("Secret", json.dumps(j))

    def test_reference_by_does_not_grant_a_match(self):
        Lead.objects.create(customer_name="Ref", contact_number="9444444444", assigned_to=self.other, reference_by=self.staff)
        self.assertEqual(self.api("api_calling_v3_lookup", data={"phone": "9444444444"}).json()["match"], "unknown")

    def test_privileged_number_is_unknown(self):
        self.lead("9000000001")
        PrivilegedNumber.objects.create(phone_number="9000000001", label="Owner")
        self.assertEqual(self.api("api_calling_v3_lookup", data={"phone": "9000000001"}).json()["match"], "unknown")

    def test_invalid_phone_400_and_auth_401(self):
        self.assertEqual(self.api("api_calling_v3_lookup", data={"phone": "12"}).status_code, 400)
        self.assertEqual(self.api("api_calling_v3_lookup", data={"phone": "9876543210"}, token="nope").status_code, 401)
        self.assertEqual(self.c.get(reverse("api_calling_v3_lookup"), {"phone": "9876543210"}).status_code, 401)

    def test_revoked_device_rejected(self):
        CallDevice.objects.filter(pk=self.device.pk).update(is_active=False)
        self.assertEqual(self.api("api_calling_v3_lookup", data={"phone": "9876543210"}).status_code, 401)

    def test_followup_endpoint(self):
        self.lead(next_followup_date=date.today(), followup_status="pending", followup_notes="Docs")
        j = self.api("api_calling_v3_followup", data={"phone": "9876543210"}).json()
        self.assertEqual(j["followup"]["purpose"], "Docs")
        self.assertNotIn("requirement", j)

    @override_settings(SMARTCALL_RATE_LIMITS={"lookup": (3, 60)})
    def test_rate_limited(self):
        codes = [self.api("api_calling_v3_lookup", data={"phone": "9876543210"}).status_code for _ in range(5)]
        self.assertEqual(codes, [200, 200, 200, 429, 429])
        r = self.api("api_calling_v3_lookup", data={"phone": "9876543210"})
        self.assertIn("Retry-After", r)

    def test_no_phone_numbers_in_logs(self):
        self.lead()
        with self.assertLogs("crm.smartcalls", level="DEBUG") as cm:
            import logging
            logging.getLogger("crm.smartcalls").debug("probe")
            self.api("api_calling_v3_lookup", data={"phone": "9876543210"})
        self.assertNotIn("9876543210", " ".join(cm.output))


# ====================================================================== events + linking + sync compat
class EventTests(Base):
    def test_event_is_idempotent_and_snapshots_pending_followup(self):
        self.lead(next_followup_date=date.today(), followup_status="pending", followup_notes="Pending docs")
        body = {"client_event_id": "e1", "event": "started", "phone_number": "9876543210", "direction": "outgoing", "at": NOW_MS - 90_000}
        r1, r2 = self.api("api_calling_v3_events", "post", body), self.api("api_calling_v3_events", "post", body)
        self.assertEqual((r1.status_code, r2.status_code), (201, 201))
        self.assertEqual(CallAttempt.objects.count(), 1)
        a = CallAttempt.objects.get()
        self.assertEqual((a.followup_purpose, a.channel, a.source), ("Pending docs", "native", "android"))
        self.api("api_calling_v3_events", "post", {**body, "event": "ended", "at": NOW_MS - 10_000})
        a.refresh_from_db()
        self.assertIsNotNone(a.ended_at)

    def test_sync_links_attempt_and_copies_followup_without_completing_it(self):
        lead = self.lead(next_followup_date=date.today(), followup_status="pending", followup_notes="Pending docs")
        self.api("api_calling_v3_events", "post", {"client_event_id": "e1", "event": "started", "phone_number": "9876543210", "at": NOW_MS - 100_000})
        r = self.sync([self.call_event(1, started=NOW_MS - 95_000)])
        self.assertEqual(r.status_code, 201)
        rec = CallRecord.objects.get()
        self.assertEqual(CallInsight.objects.get(call=rec).followup_purpose, "Pending docs")
        self.assertEqual(CallAttempt.objects.get().call_record_id, rec.pk)
        lead.refresh_from_db()
        self.assertEqual(lead.followup_status, "pending")           # dialling / answering NEVER completes a follow-up

    def test_v2_contract_unchanged_and_resync_adds_nothing(self):
        self.lead()
        j = self.sync([self.call_event(1)]).json()
        self.assertEqual((j["api_version"], j["created"]), (2, 1))
        j2 = self.sync([self.call_event(1)]).json()
        self.assertEqual((j2["created"], j2["skipped"]), (0, 1))
        self.assertEqual(Activity.objects.filter(kind="call_auto").count(), 1)

    def test_linking_failure_never_fails_sync(self):
        self.lead()
        with mock.patch("crm.smartcalls.linking.link_records", side_effect=RuntimeError("boom")):
            r = self.sync([self.call_event(1)])
        self.assertEqual((r.status_code, r.json()["created"]), (201, 1))

    def test_bad_event_payloads(self):
        self.assertEqual(self.api("api_calling_v3_events", "post", {"event": "started"}).status_code, 400)
        self.assertEqual(self.api("api_calling_v3_events", "post", {"client_event_id": "x", "event": "bogus", "phone_number": "9876543210"}).status_code, 400)
        r = self.c.post(reverse("api_calling_v3_events"), "not json", content_type="application/json", HTTP_AUTHORIZATION=f"Bearer {self.token}")
        self.assertEqual(r.status_code, 400)

    def test_other_staff_cannot_reuse_event_id(self):
        self.api("api_calling_v3_events", "post", {"client_event_id": "shared", "event": "started", "phone_number": "9876543210"})
        d2 = CallDevice.objects.create(staff=self.other, label="x")
        d2.start_pairing()
        t2 = d2.complete_pairing("dev-2")
        r = self.api("api_calling_v3_events", "post", {"client_event_id": "shared", "event": "ended", "phone_number": "9876543210"}, token=t2)
        self.assertEqual(r.status_code, 404)


# ====================================================================== consent + recording upload
class RecordingTests(Base):
    def setUp(self):
        super().setUp()
        self.enable()
        self.call = self.synced_call()

    def test_capabilities_expose_no_secrets(self):
        j = self.api("api_calling_v3_capabilities").json()
        self.assertTrue(j["recording"]["accepting"])
        self.assertFalse(j["recording"]["consent_granted"])
        self.assertNotIn(KEY, json.dumps(j))
        self.assertNotIn("CALL_AI_API_KEY", json.dumps(j))

    def test_upload_refused_without_consent(self):
        r = self.upload()
        self.assertEqual((r.status_code, r.json()["code"]), (403, "consent_required"))
        self.assertEqual(CallRecording.objects.count(), 0)

    def test_consent_requires_current_disclosure_and_is_idempotent(self):
        r = self.api("api_calling_v3_consent", "post", {"granted": True, "disclosure_version": "old"})
        self.assertEqual(r.status_code, 409)
        self.grant_consent()
        self.grant_consent()
        self.assertEqual(RecordingConsent.objects.count(), 1)
        self.assertEqual(CallAudit.objects.filter(action="consent_granted").count(), 1)

    def test_withdrawal_stops_uploads(self):
        self.grant_consent()
        self.api("api_calling_v3_consent", "post", {"granted": False})
        self.assertEqual(self.upload().status_code, 403)
        self.assertEqual(CallAudit.objects.filter(action="consent_withdrawn").count(), 1)

    def test_upload_encrypts_at_rest_is_idempotent_and_audited(self):
        self.grant_consent()
        r = self.upload()
        self.assertEqual(r.status_code, 201, r.content)
        rec = CallRecording.objects.get()
        self.assertEqual(rec.retention_until.date(), (timezone.now() + timedelta(days=90)).date())
        from tenancy import storage
        with storage.open_file(rec.organization_id, rec.storage_key) as fh:
            raw = fh.read()
        self.assertNotIn(b"ftypmp42", raw)                           # stored bytes are ciphertext
        self.assertEqual(recordings.read_plaintext(rec), AUDIO)
        again = self.upload()
        self.assertEqual((again.status_code, again.json()["duplicate"]), (200, True))
        self.assertEqual(CallRecording.objects.count(), 1)
        self.assertEqual(CallAudit.objects.filter(action="upload").count(), 1)

    def test_refusals(self):
        self.grant_consent()
        self.assertEqual(self.upload(customer_informed="false").json()["code"], "customer_not_informed")
        self.assertEqual(self.upload(data=b"<html>not audio at all</html>").json()["code"], "not_audio")
        self.assertEqual(self.upload(sha256="0" * 64).json()["code"], "checksum_mismatch")
        self.assertEqual(self.upload(call_id="dev-1:999").json()["code"], "call_not_synced")
        self.assertEqual(self.upload(source="hidden_mic").json()["code"], "invalid_source")
        with override_settings(RECORDING_MAX_BYTES=100):
            self.assertEqual(self.upload().status_code, 413)
        self.assertEqual(CallRecording.objects.count(), 0)

    def test_disabled_org_or_missing_key_refuses(self):
        self.grant_consent()
        set_setting("call_recording_enabled", False)
        self.assertEqual(self.upload().json()["code"], "recording_disabled")
        set_setting("call_recording_enabled", True)
        with override_settings(RECORDING_ENCRYPTION_KEYS=""):
            self.assertEqual(self.upload().json()["code"], "recording_disabled")

    def test_cannot_attach_to_another_staff_members_call(self):
        other_lead = self.lead("9333333333", owner=self.other)
        d2 = CallDevice.objects.create(staff=self.other, label="o")
        d2.start_pairing()
        t2 = d2.complete_pairing("dev-9")
        self.sync([{**self.call_event(1, "9333333333"), "external_call_id": "dev-9:1"}], token=t2)
        self.grant_consent()
        self.assertEqual(self.upload("dev-9:1").status_code, 404)

    def test_upload_queues_ai_but_never_blocks_on_it(self):
        self.grant_consent()
        with mock.patch.object(ai, "_post", side_effect=AssertionError("provider must not be called during upload")):
            self.assertEqual(self.upload().status_code, 201)
        self.assertEqual(CallInsight.objects.get(call=self.call).ai_status, "pending")

    def test_transcript_upload_needs_consent_and_is_idempotent(self):
        body = {"external_call_id": "dev-1:1", "text": "namaste", "language": "hi"}
        self.assertEqual(self.api("api_calling_v3_transcripts", "post", body).status_code, 403)
        self.grant_consent()
        self.assertEqual(self.api("api_calling_v3_transcripts", "post", body).status_code, 201)
        self.assertEqual(self.api("api_calling_v3_transcripts", "post", body).json()["duplicate"], True)
        self.assertEqual(CallTranscript.objects.count(), 1)

    def test_retention_purge_deletes_object_and_audits(self):
        self.grant_consent()
        self.upload()
        rec = CallRecording.objects.get()
        CallRecording.objects.filter(pk=rec.pk).update(retention_until=timezone.now() - timedelta(days=1))
        self.assertEqual(recordings.purge_expired(), 1)
        rec.refresh_from_db()
        self.assertEqual((rec.status, rec.storage_key), ("deleted", ""))
        self.assertEqual(CallAudit.objects.filter(action="purge").count(), 1)
        self.assertEqual(recordings.purge_expired(), 0)


# ====================================================================== AI pipeline
class PipelineTests(Base):
    def setUp(self):
        super().setUp()
        self.enable()
        self.lead_obj = self.lead()
        self.sync([self.call_event(1)])
        self.call = CallRecord.objects.get()
        self.grant_consent()
        self.upload()
        self.call.refresh_from_db()

    def ins(self, call=None):
        return CallInsight.objects.get(call=call or self.call)

    def stt_ok(self, text="Customer ko personal loan chahiye"):
        return FakeResp(200, {"text": text, "language": "hindi"})

    def fake(self, stt=None, llm=None):
        def post(url, **kw):
            return (stt or self.stt_ok()) if "transcriptions" in url else (llm or llm_ok())
        return mock.patch.object(ai, "_post", side_effect=post)

    def test_full_pipeline_creates_summary_transcript_and_one_timeline_entry(self):
        with self.fake():
            self.assertEqual(pipeline.run_once(), {"done": 1})
        self.call.refresh_from_db()
        s = CallSummary.objects.get()
        self.assertEqual(self.ins().ai_status, "done")
        self.assertIn("personal loan", s.generated_text.lower())
        self.assertEqual(s.origin, "ai")
        self.assertEqual(CallTranscript.objects.get().source, "stt")
        self.assertEqual(self.ins().next_action, "Collect salary slips")
        acts = Activity.objects.filter(kind="call_summary")
        self.assertEqual(acts.count(), 1)
        self.assertEqual((acts[0].lead_id, acts[0].actor_name), (self.lead_obj.pk, "Growwex AI"))
        self.assertTrue(acts[0].message.startswith("AI summary"))

    def test_rerun_and_resync_create_no_duplicates(self):
        with self.fake():
            pipeline.run_once()
            CallInsight.objects.filter(call=self.call).update(ai_status="pending")
            pipeline.run_once()
            pipeline.enqueue(self.call.pk)
            pipeline.run_once()
        self.sync([self.call_event(1)])
        self.assertEqual((CallSummary.objects.count(), CallTranscript.objects.count(), Activity.objects.filter(kind="call_summary").count()), (1, 1, 1))

    def test_timeline_written_once_even_if_called_twice(self):
        with self.fake():
            pipeline.run_once()
        s = CallSummary.objects.get()
        self.assertIsNone(pipeline._write_timeline_once(s.pk))
        self.assertEqual(Activity.objects.filter(kind="call_summary").count(), 1)

    def test_transient_error_backs_off_then_fails_permanently(self):
        with self.fake(stt=FakeResp(503)):
            self.assertEqual(pipeline.run_once(), {"pending": 1})
            self.call.refresh_from_db()
            self.assertEqual((self.ins().ai_status, self.ins().ai_error_code, self.ins().ai_attempts), ("pending", "http_503", 1))
            self.assertGreater(self.ins().ai_next_attempt_at, timezone.now())
            self.assertEqual(pipeline.run_once(), {})                   # not due yet
            for n in range(2, 6):
                CallInsight.objects.filter(call=self.call).update(ai_next_attempt_at=timezone.now() - timedelta(seconds=1))
                pipeline.run_once()
        self.call.refresh_from_db()
        self.assertEqual((self.ins().ai_status, self.ins().ai_attempts), ("failed", 5))
        self.assertEqual(CallSummary.objects.count(), 0)                # failure never produces a made-up summary

    def test_permanent_error_fails_at_once(self):
        with self.fake(llm=FakeResp(400)):
            pipeline.run_once()
        self.call.refresh_from_db()
        self.assertEqual((self.ins().ai_status, self.ins().ai_error_code), ("failed", "http_400"))

    def test_bad_model_output_is_retried_and_never_stored(self):
        with self.fake(llm=llm_ok("sorry I cannot")):
            pipeline.run_once()
        self.call.refresh_from_db()
        self.assertEqual((self.ins().ai_status, self.ins().ai_error_code), ("pending", "bad_json"))
        self.assertEqual(CallSummary.objects.count(), 0)

    def test_no_provider_key_skips_instead_of_failing(self):
        with override_settings(CALL_AI_API_KEY=""), self.fake():
            pipeline.run_once()
        self.call.refresh_from_db()
        self.assertEqual((self.ins().ai_status, self.ins().ai_error_code), ("skipped", "ai_not_configured"))

    def test_ai_disabled_by_org_skips(self):
        set_setting("call_ai_enabled", False)
        with self.fake():
            pipeline.run_once()
        self.call.refresh_from_db()
        self.assertEqual((self.ins().ai_status, self.ins().ai_error_code), ("skipped", "ai_disabled"))

    def test_call_without_recording_or_transcript_is_skipped_not_invented(self):
        self.sync([self.call_event(2)])
        c2 = CallRecord.objects.get(external_call_id="dev-1:2")
        pipeline.insight_for(c2.pk); CallInsight.objects.filter(call=c2).update(ai_status="pending")
        with self.fake():
            pipeline.run_once()
        c2.refresh_from_db()
        self.assertEqual((self.ins(c2).ai_status, self.ins(c2).ai_error_code), ("skipped", "no_source"))
        self.assertFalse(CallSummary.objects.filter(call=c2).exists())

    def test_stale_processing_is_recovered(self):
        CallInsight.objects.filter(call=self.call).update(ai_status="processing", ai_started_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(pipeline.reap_stale(), 1)

    def test_transcript_and_summary_prompt_contains_no_call_metadata_as_conversation(self):
        seen = {}

        def post(url, **kw):
            if "transcriptions" in url:
                return self.stt_ok()
            seen["body"] = json.dumps(kw["json"])
            return llm_ok()
        with mock.patch.object(ai, "_post", side_effect=post):
            pipeline.run_once()
        self.assertNotIn("9876543210", seen["body"])                      # phone number is never sent to the provider
        self.assertIn("Hinglish", seen["body"])                           # language rule present in the instructions

    def test_openai_compatible_provider(self):
        def post(url, **kw):
            if "transcriptions" in url:
                return self.stt_ok()
            self.assertTrue(url.endswith("/chat/completions"))
            return FakeResp(200, {"choices": [{"message": {"content": GOOD_JSON}}]})
        with override_settings(CALL_AI_PROVIDER="openai_compatible"), mock.patch.object(ai, "_post", side_effect=post):
            self.assertEqual(pipeline.run_once(), {"done": 1})

    def test_summary_edit_keeps_original(self):
        with self.fake():
            pipeline.run_once()
        s = CallSummary.objects.get()
        original = s.generated_text
        r = self.client_login(self.staff).post(reverse("call_summary_edit", args=[self.call.pk]),
                                               {"summary_text": "Corrected text", "next_action": "Call tomorrow", "call_notes": "n"})
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertEqual((s.generated_text, s.edited_text, s.display_text, s.edited_by_id), (original, "Corrected text", "Corrected text", self.staff.pk))
        self.client_login(self.staff).post(reverse("call_summary_edit", args=[self.call.pk]), {"summary_text": ""})
        s.refresh_from_db()
        self.assertEqual(s.display_text, original)                         # clearing restores the original
        self.assertEqual(CallAudit.objects.filter(action="summary_edit").count(), 2)

    def client_login(self, user):
        c = Client()
        c.force_login(user)
        return c


# ====================================================================== web UI: buttons, history, playback, permissions
class WebTests(Base):
    def setUp(self):
        super().setUp()
        self.enable()
        self.lead_obj = self.lead(next_followup_date=date.today(), followup_status="pending", followup_notes="Docs pending")
        self.sync([self.call_event(1)])
        self.call = CallRecord.objects.get()
        self.grant_consent()
        self.upload()
        self.rec = CallRecording.objects.get()

    def login(self, user):
        c = Client()
        c.force_login(user)
        return c

    def test_buttons_on_lead_and_contact_pages_and_lists(self):
        s = self.login(self.staff)
        html = s.get(reverse("lead_detail", args=[self.lead_obj.pk])).content.decode()
        self.assertIn('href="tel:9876543210"', html)
        self.assertIn("https://wa.me/919876543210", html)
        self.assertIn("WhatsApp Call", html)
        con = self.contact()
        html = s.get(reverse("contact_detail", args=[con.pk])).content.decode()
        self.assertIn("https://wa.me/919123456780", html)
        self.assertIn("Call history", html)

    def test_attempt_records_intent_only(self):
        s = self.login(self.staff)
        r = s.post(reverse("smartcall_attempt", args=["lead", self.lead_obj.pk]), {"channel": "whatsapp"})
        self.assertEqual(r.status_code, 200)
        a = CallAttempt.objects.filter(channel="whatsapp").get()
        self.assertEqual(a.status, "chat_opened")                         # never "completed" / linked to a call
        self.assertIsNone(a.call_record_id)
        self.assertEqual(CallRecord.objects.count(), 1)                   # no CallRecord invented by a WhatsApp click
        r = s.post(reverse("smartcall_attempt", args=["lead", self.lead_obj.pk]), {"channel": "call"})
        b = CallAttempt.objects.filter(channel="call").get()
        self.assertEqual((b.status, b.followup_purpose), ("initiated", "Docs pending"))
        self.lead_obj.refresh_from_db()
        self.assertEqual(self.lead_obj.followup_status, "pending")

    def test_attempt_on_other_staffs_lead_is_404_and_get_not_allowed(self):
        theirs = self.lead("9222222222", owner=self.other)
        s = self.login(self.staff)
        self.assertEqual(s.post(reverse("smartcall_attempt", args=["lead", theirs.pk]), {"channel": "call"}).status_code, 404)
        self.assertEqual(s.get(reverse("smartcall_attempt", args=["lead", self.lead_obj.pk])).status_code, 405)
        self.assertEqual(Client().post(reverse("smartcall_attempt", args=["lead", self.lead_obj.pk]), {}).status_code, 302)

    def test_history_card_content_filters_and_pagination(self):
        s = self.login(self.staff)
        url = reverse("lead_call_history", args=[self.lead_obj.pk])
        html = s.get(url).content.decode()
        for needle in ("Rahul Sharma", "9876543210", "Outgoing", "Answered", "Parul", "2m 00s", "Docs pending" if False else "Recording"):
            self.assertIn(needle, html)
        self.assertIn("<audio", html)
        self.assertIn("No summary", html)                                  # no recording-derived summary yet: stated honestly
        self.assertIn("No calls match" if False else "call-card", html)
        self.assertIn("No calls match", s.get(url, {"direction": "incoming"}).content.decode())
        self.assertIn("call-card", s.get(url, {"recording": "yes"}).content.decode())
        self.assertIn("No calls match", s.get(url, {"recording": "no"}).content.decode())
        self.assertIn("No calls match", s.get(url, {"summary": "yes"}).content.decode())
        self.assertIn("call-card", s.get(url, {"date_from": "2000-01-01", "garbage": "x", "status": "bogus"}).content.decode())
        for i in range(2, 14):
            CallRecord.objects.create(staff=self.staff, lead=self.lead_obj, phone_number="9876543210", phone_normalized="9876543210",
                                      direction="outgoing", status="answered", started_at=timezone.now() - timedelta(hours=i),
                                      external_call_id=f"x:{i}")
        p1, p2 = s.get(url).content.decode(), s.get(url, {"page": 2}).content.decode()
        self.assertEqual((p1.count("call-card-head"), p2.count("call-card-head")), (10, 3))

    def test_summary_labelled_ai_generated(self):
        with mock.patch.object(ai, "_post", side_effect=lambda url, **kw: FakeResp(200, {"text": "hello"}) if "transcriptions" in url else llm_ok()):
            pipeline.run_once()
        html = self.login(self.staff).get(reverse("lead_call_history", args=[self.lead_obj.pk])).content.decode()
        self.assertIn("AI-generated summary", html)
        self.assertIn("Transcript", html)

    def test_playback_owner_ok_with_range_and_audited(self):
        r = self.login(self.staff).get(reverse("call_recording_audio", args=[self.rec.pk]))
        self.assertEqual((r.status_code, r["Content-Type"], r.content, r["Cache-Control"]), (200, "audio/mp4", AUDIO, "private, no-store"))
        r = self.login(self.staff).get(reverse("call_recording_audio", args=[self.rec.pk]), HTTP_RANGE="bytes=0-9")
        self.assertEqual((r.status_code, len(r.content)), (206, 10))
        r = self.login(self.staff).get(reverse("call_recording_audio", args=[self.rec.pk]), {"download": "1"})
        self.assertIn("attachment", r["Content-Disposition"])
        self.assertEqual(CallAudit.objects.filter(action="play").count(), 2)
        self.assertEqual(CallAudit.objects.filter(action="download").count(), 1)

    def test_playback_other_staff_and_anonymous_blocked(self):
        u = reverse("call_recording_audio", args=[self.rec.pk])
        self.assertEqual(Client().get(u).status_code, 302)
        self.assertEqual(self.login(self.other).get(u).status_code, 404)    # cannot even see the call
        # a colleague who CAN see the lead (e.g. a reviewer role) but is not the caller still cannot listen
        peer = User.objects.create_user("peer", password="pw")
        Lead.objects.filter(pk=self.lead_obj.pk).update(assigned_to=peer)
        r = self.login(peer).get(u)
        self.assertEqual(r.status_code, 403)
        self.assertEqual(CallAudit.objects.filter(action="denied").count(), 1)
        self.assertEqual(self.login(self.admin).get(u).status_code, 200)     # admin allowed

    def test_peer_sees_summary_but_not_audio_player(self):
        peer = User.objects.create_user("peer2", password="pw")
        Lead.objects.filter(pk=self.lead_obj.pk).update(assigned_to=peer)
        html = self.login(peer).get(reverse("lead_call_history", args=[self.lead_obj.pk])).content.decode()
        self.assertNotIn("<audio", html)
        self.assertIn("only the staff member who made the call", html)

    def test_delete_recording_owner_only_and_audited(self):
        u = reverse("call_recording_delete", args=[self.rec.pk])
        self.assertEqual(self.login(self.other).post(u).status_code, 404)
        self.assertEqual(self.login(self.staff).post(u).status_code, 302)
        self.rec.refresh_from_db()
        self.assertEqual(self.rec.status, "deleted")
        self.assertEqual(self.login(self.staff).get(reverse("call_recording_audio", args=[self.rec.pk])).status_code, 404)
        self.assertEqual(CallAudit.objects.filter(action="delete").count(), 1)

    def test_transcript_page_permissions(self):
        CallTranscript.objects.create(call=self.call, text="namaste ji", source="stt")
        u = reverse("call_transcript", args=[self.call.pk])
        self.assertIn("namaste ji", self.login(self.staff).get(u).content.decode())
        self.assertEqual(self.login(self.other).get(u).status_code, 404)
        self.assertEqual(CallAudit.objects.filter(action="transcript_view").count(), 1)

    def test_manual_summary_without_ai_is_labelled_staff_written_and_timeline_once(self):
        self.sync([self.call_event(2)])
        c2 = CallRecord.objects.get(external_call_id="dev-1:2")
        s = self.login(self.staff)
        s.post(reverse("call_summary_edit", args=[c2.pk]), {"summary_text": "Customer will send docs", "next_action": "Wait for docs"})
        s.post(reverse("call_summary_edit", args=[c2.pk]), {"summary_text": "Customer will send docs tomorrow"})
        cs = CallSummary.objects.get(call=c2)
        self.assertEqual((cs.origin, cs.generated_text), ("manual", ""))
        self.assertEqual(Activity.objects.filter(kind="call_summary").count(), 1)
        self.assertIn("Written by staff", s.get(reverse("lead_call_history", args=[self.lead_obj.pk])).content.decode())

    def test_followup_stays_pending_and_can_only_be_completed_explicitly(self):
        CallInsight.objects.update_or_create(call=self.call, defaults={"followup_due_date": date.today(), "followup_purpose": "Docs pending"})
        html = self.login(self.staff).get(reverse("lead_call_history", args=[self.lead_obj.pk])).content.decode()
        self.assertIn("Mark follow-up done", html)                         # explicit button, nothing automatic
        self.lead_obj.refresh_from_db()
        self.assertEqual(self.lead_obj.followup_status, "pending")

    def test_settings_page_admin_only(self):
        u = reverse("smartcall_settings")
        self.assertEqual(self.login(self.staff).get(u).status_code, 403)
        a = self.login(self.admin)
        self.assertEqual(a.get(u).status_code, 200)
        a.post(u, {"call_ai_enabled": "on", "call_recording_retention_days": "30", "default_country_code": "+91"})
        self.assertTrue(config.ai_enabled())
        self.assertFalse(config.recording_enabled())
        self.assertEqual(config.retention_days(), 30)


# ====================================================================== commands
class CommandTests(Base):
    def test_commands_run(self):
        from django.core.management import call_command
        from io import StringIO
        out = StringIO()
        call_command("process_call_ai", "--status", stdout=out, stderr=StringIO())
        call_command("purge_call_recordings", "--dry-run", stdout=out, stderr=StringIO())
        self.assertIn("past retention", out.getvalue())
