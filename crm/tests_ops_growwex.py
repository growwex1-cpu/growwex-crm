"""
Growwex-specific checks for the integrated reliability manager (the source system's own tests are in
tests_hardening_ops / tests_hardening_autonomy / tests_reliability).

    python manage.py test crm.tests_ops_growwex --settings=kota_money.settings_test -v 2
"""
import datetime
import importlib.util
import os
import pathlib
from unittest import mock

from tenancy.models import PlatformOwner
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import AuditLog, BackgroundJob
from .ops import analyzer, limits, metrics, workload
from .tests_hardening_ops import codes, snap

User = get_user_model()


class SafeDefaultsTests(SimpleTestCase):
    """Automatic behaviour must be OFF unless an operator opts in with an environment variable."""

    def _load_settings(self, env):
        path = pathlib.Path(__file__).resolve().parent.parent / "kota_money" / "settings.py"
        clean = {k: v for k, v in os.environ.items() if not k.startswith("OPS_")}
        with mock.patch.dict(os.environ, {**clean, **env}, clear=True):
            spec = importlib.util.spec_from_file_location("settings_probe", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        return mod

    def test_automation_is_off_by_default_measurement_is_on(self):
        s = self._load_settings({"DJANGO_SECRET_KEY": "x"})
        self.assertFalse(s.OPS_AUTO_ANALYZE)
        self.assertFalse(s.OPS_AUTO_MITIGATION)
        self.assertFalse(s.OPS_KILL_SWITCH)
        self.assertTrue(s.OPS_ENABLED)
        self.assertEqual(s.CRM_JOBS_MODE, "thread")

    def test_operator_can_opt_in_and_kill_switch_via_environment(self):
        s = self._load_settings({"DJANGO_SECRET_KEY": "x", "OPS_AUTO_ANALYZE": "1", "OPS_AUTO_MITIGATION": "1",
                                 "OPS_KILL_SWITCH": "1"})
        self.assertTrue(s.OPS_AUTO_ANALYZE and s.OPS_AUTO_MITIGATION and s.OPS_KILL_SWITCH)

    def test_middleware_is_installed_after_whitenoise_and_before_sessions(self):
        from django.conf import settings

        mw = [m.replace('"', "").replace("'", "") for m in settings.MIDDLEWARE]
        self.assertIn("crm.ops.middleware.OpsMiddleware", mw)
        self.assertLess(mw.index("whitenoise.middleware.WhiteNoiseMiddleware"), mw.index("crm.ops.middleware.OpsMiddleware"))
        self.assertLess(mw.index("crm.ops.middleware.OpsMiddleware"),
                        mw.index("django.contrib.sessions.middleware.SessionMiddleware"))
        self.assertLess(mw.index("crm.ops.middleware.OpsMiddleware"), mw.index("crm.middleware.AttendanceRequiredMiddleware"))


class WorkloadClassificationTests(SimpleTestCase):
    def test_inbound_whatsapp_webhook_and_attendance_are_never_deferrable(self):
        for name in ("whatsapp_webhook", "attendance_status", "followup_complete", "lunch_notice_dismiss"):
            self.assertEqual(workload.classify(name, "GET"), workload.CRITICAL, name)

    def test_reports_and_bi_feed_are_heavy_reads_only(self):
        for name in ("reports", "reports_export", "bi_data"):
            self.assertEqual(workload.classify(name, "GET"), workload.HEAVY, name)
            self.assertEqual(workload.classify(name, "POST"), workload.CRITICAL, name)   # a write is never deferred

    def test_roles_and_engage_pages_are_never_shed(self):
        for name in ("role_list", "role_edit", "overview", "whatsapp_cloud_api", "design_system"):
            self.assertEqual(workload.classify(name, "GET"), workload.INTERACTIVE, name)

    def test_unknown_route_defaults_to_interactive(self):
        self.assertEqual(workload.classify("brand_new_page", "GET"), workload.INTERACTIVE)


class WhatsAppHealthTests(SimpleTestCase):
    def test_failed_forwards_raise_a_finding_only_above_the_threshold(self):
        self.assertNotIn("whatsapp_forward_failed", codes(analyzer.analyze(snap(backlog={"wa_failed": 4}))))
        found = analyzer.analyze(snap(backlog={"wa_failed": 5, "wa_pending": 2}))
        self.assertIn("whatsapp_forward_failed", codes(found))
        self.assertEqual([f.action for f in found if f.code == "whatsapp_forward_failed"], [""])   # advice only, no action

    def test_old_due_forward_is_flagged_with_severity(self):
        self.assertNotIn("whatsapp_forward_delayed", codes(analyzer.analyze(snap(backlog={"wa_oldest_age_s": 30}))))
        crit = [f for f in analyzer.analyze(snap(backlog={"wa_oldest_age_s": 3600})) if f.code == "whatsapp_forward_delayed"]
        self.assertEqual(crit[0].severity, analyzer.CRITICAL)

    def test_missing_whatsapp_figures_never_break_the_analyzer(self):
        self.assertEqual(analyzer.analyze(snap()), [])


@override_settings(ATTENDANCE_ENFORCED=False)
class GrowwexIntegrationTests(TestCase):
    def setUp(self):
        cache.clear()
        limits.reset()
        self.addCleanup(limits.reset)
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True)
        PlatformOwner.objects.get_or_create(user=self.admin)
        self.staff = User.objects.create_user("rahul", password="pw")

    def test_backlog_reports_whatsapp_outbox_counts(self):
        from engage.models import WhatsAppForwardDelivery, WhatsAppRawEvent

        ev = WhatsAppRawEvent.objects.create(body=b"{}", body_sha256="a" * 64)
        past = timezone.now() - datetime.timedelta(minutes=10)
        WhatsAppForwardDelivery.objects.create(event=ev, target="n8n", status="pending", next_attempt_at=past)
        ev2 = WhatsAppRawEvent.objects.create(body=b"{2}", body_sha256="b" * 64)
        WhatsAppForwardDelivery.objects.create(event=ev2, target="n8n", status="failed", next_attempt_at=past)
        bl = metrics.backlog()
        self.assertEqual((bl["wa_pending"], bl["wa_failed"]), (1, 1))
        self.assertGreaterEqual(bl["wa_oldest_age_s"], 590)

    def test_dashboard_shows_whatsapp_rows_to_admin_and_is_forbidden_for_staff(self):
        a = Client()
        a.force_login(self.admin)
        r = a.get(reverse("ops_dashboard"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "WhatsApp forwards pending")
        self.assertContains(r, "Server resources")
        s = Client()
        s.force_login(self.staff)
        self.assertEqual(s.get(reverse("ops_dashboard")).status_code, 403)
        for op in ({"op": "kill_switch", "state": "on"}, {"op": "run"}, {"op": "apply", "action": "extend_report_cache"}):
            self.assertEqual(s.post(reverse("ops_dashboard"), op).status_code, 403)
        self.assertFalse(AuditLog.objects.filter(action__startswith="ops_").exists())

    def test_operations_nav_link_is_for_admins_only(self):
        a = Client()
        a.force_login(self.admin)
        self.assertContains(a.get(reverse("dashboard")), reverse("ops_dashboard"))
        s = Client()
        s.force_login(self.staff)
        self.assertNotContains(s.get(reverse("dashboard")), reverse("ops_dashboard"))

    def test_report_export_respects_the_concurrency_guard(self):
        a = Client()
        a.force_login(self.admin)
        with override_settings(OPS_MAX_CONCURRENT_EXPORTS=1):
            self.assertTrue(limits._semaphore("export", 1).acquire(blocking=False))     # another export is "running"
            r = a.get(reverse("reports_export"), {"fmt": "csv"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r["Retry-After"], "30")

    def test_queued_export_download_is_limited_to_creator_or_admin(self):
        job = BackgroundJob.objects.create(kind="export", title="Lead export (csv)", status="done", created_by=self.admin,
                                           params={"model": "lead"}, result={})
        s = Client()
        s.force_login(self.staff)
        self.assertEqual(s.get(reverse("deferred_export_download", args=[job.pk])).status_code, 404)
        a = Client()
        a.force_login(self.admin)
        self.assertEqual(a.get(reverse("deferred_export_download", args=[job.pk])).status_code, 410)   # no stored file

    def test_healthz_is_public(self):
        self.assertEqual(Client().get(reverse("healthz")).json(), {"status": "ok"})
