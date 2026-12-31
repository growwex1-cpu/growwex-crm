"""
Run:  python manage.py test crm.tests_error_pages --settings=kota_money.settings_test

Premium 503 / 500 pages: content, status codes, Retry-After, reference id, safe Try Again (never re-POSTs), no internal
detail leaked, works with the database down, only 503/500 use it (404/403 untouched), request ids reach logs/headers.
"""
import logging
import pathlib
from unittest import mock

from tenancy.models import PlatformOwner
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.db import OperationalError
from django.test import Client, RequestFactory, SimpleTestCase, TestCase, override_settings

from . import error_views
from .request_context import RequestIdFilter, request_id_var

User = get_user_model()
HTML = {"HTTP_ACCEPT": "text/html,application/xhtml+xml"}


def make_request(method="get", path="/leads/?page=2", user=None, **extra):
    request = getattr(RequestFactory(), method)(path, **extra)
    request.user = user or AnonymousUser()
    request.request_id = "ref-abc123"
    return request


class PageContent(SimpleTestCase):
    def html(self, response):
        return response.content.decode()

    def test_busy_page_has_the_required_content_and_status(self):
        response = error_views.busy_response(make_request(**HTML))
        body = self.html(response)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "30")
        self.assertEqual(response["X-Request-ID"], "ref-abc123")
        self.assertEqual(response["Cache-Control"], "no-store")
        for text in ("Our servers are temporarily busy. Your data is safe. Please try again in a moment.",
                     "Your data is protected.", "Try Again", "contact your Growwex administrator", "ref-abc123", "Growwex CRM"):
            self.assertIn(text, body)

    def test_heading_apostrophe_is_present_in_some_form(self):
        body = self.html(error_views.busy_response(make_request(**HTML)))
        self.assertTrue("We're experiencing a little delay" in body or "We&#x27;re experiencing a little delay" in body)

    def test_get_try_again_is_a_plain_link_to_the_same_page(self):
        body = self.html(error_views.busy_response(make_request(**HTML)))
        self.assertIn('href="/leads/?page=2"', body)
        self.assertNotIn("<form", body)
        self.assertNotIn('http-equiv="refresh"', body)         # nothing retries automatically
        self.assertNotIn("setTimeout", body)
        self.assertNotIn("fetch(", body)

    def test_failed_post_is_never_resubmitted(self):
        request = make_request("post", "/leads/new/", **HTML)
        body = self.html(error_views.busy_response(request))
        self.assertIn("Go Back and Try Again", body)
        self.assertIn("will not resend your form automatically", body)
        self.assertNotIn('href="/leads/new/"', body)           # no link that would re-issue the failed request
        self.assertNotIn("<form", body)

    def test_back_to_dashboard_only_for_signed_in_users(self):
        anonymous = self.html(error_views.busy_response(make_request(**HTML)))
        self.assertNotIn("Back to Dashboard", anonymous)
        user = mock.Mock(is_authenticated=True)
        signed_in = self.html(error_views.busy_response(make_request(user=user, **HTML)))
        self.assertIn("Back to Dashboard", signed_in)

    def test_500_page_uses_status_500_and_shows_only_a_reference(self):
        response = error_views.server_error(make_request(**HTML))
        body = self.html(response)
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("Retry-After", response)
        self.assertIn("ref-abc123", body)
        self.assertIn("Your data is protected.", body)
        for leak in ("Traceback", "File \"", "django", "psycopg", "SELECT ", "DATABASE_URL", "SECRET_KEY"):
            self.assertNotIn(leak, body)

    def test_content_negotiation(self):
        json_response = error_views.busy_response(make_request(HTTP_ACCEPT="application/json"))
        self.assertEqual(json_response.status_code, 503)
        self.assertEqual(json_response["Content-Type"], "application/json")
        self.assertIn(b"ref-abc123", json_response.content)
        xhr = error_views.busy_response(make_request(HTTP_X_REQUESTED_WITH="XMLHttpRequest"))
        self.assertEqual(xhr["Content-Type"], "application/json")
        plain = error_views.busy_response(make_request(), "busy right now")                  # no Accept header: previous plain text
        self.assertEqual((plain.status_code, plain.content, plain["Retry-After"]), (503, b"busy right now", "30"))

    def test_page_is_responsive_and_has_no_gradient_buttons(self):
        source = (pathlib.Path(settings.BASE_DIR) / "templates" / "errors" / "service_unavailable.html").read_text()
        self.assertIn('name="viewport"', source)
        self.assertIn("@media (max-width:560px)", source)
        css = source[source.index("<style>"):source.index("</style>")]
        self.assertNotIn("gradient", css)

    def test_template_is_standalone(self):
        source = (pathlib.Path(settings.BASE_DIR) / "templates" / "errors" / "service_unavailable.html").read_text()
        self.assertNotIn("{% extends", source)
        self.assertNotIn("{% csrf_token", source)
        self.assertNotIn("{% url", source)                       # no URL reversing / DB-backed context needed


class WorksWithoutTheDatabase(SimpleTestCase):
    """The error page is the thing people see when the database is the problem: it must not need it."""

    def test_pages_render_when_every_database_access_fails(self):
        class BrokenUser:
            @property
            def is_authenticated(self):
                raise OperationalError("database is down")

        request = make_request(user=BrokenUser(), **HTML)
        with mock.patch("django.db.backends.base.base.BaseDatabaseWrapper.ensure_connection", side_effect=OperationalError("down")):
            busy = error_views.busy_response(request)
            error = error_views.server_error(request)
        self.assertEqual((busy.status_code, error.status_code), (503, 500))
        self.assertIn(b"Your data is protected.", busy.content)
        self.assertNotIn(b"Back to Dashboard", busy.content)      # could not confirm the sign-in: simply omitted

    def test_error_handler_never_raises(self):
        with mock.patch("crm.error_views.render_to_string", side_effect=RuntimeError("template broke")):
            response = error_views.server_error(make_request(**HTML))
        self.assertEqual(response.status_code, 500)
        self.assertIn(b"ref-abc123", response.content)


class RequestIds(SimpleTestCase):
    def test_log_filter_stamps_the_current_request_id(self):
        record = logging.LogRecord("crm.ops", logging.WARNING, __file__, 1, "slow request", None, None)
        token = request_id_var.set("rid-777")
        try:
            self.assertTrue(RequestIdFilter().filter(record))
        finally:
            request_id_var.reset(token)
        self.assertEqual(record.request_id, "rid-777")
        outside = logging.LogRecord("crm", logging.INFO, __file__, 1, "x", None, None)
        RequestIdFilter().filter(outside)
        self.assertEqual(outside.request_id, "-")

    def test_logging_config_includes_the_request_id(self):
        self.assertIn("rid=%(request_id)s", settings.LOGGING["formatters"]["with_request_id"]["format"])
        self.assertIn("request_id", settings.LOGGING["handlers"]["console"]["filters"])


@override_settings(ATTENDANCE_ENFORCED=False)
class ThroughTheStack(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True)
        PlatformOwner.objects.get_or_create(user=self.admin)
        self.staff = User.objects.create_user("rahul", password="pw")
        self.client_admin = Client(raise_request_exception=False)
        self.client_admin.force_login(self.admin)

    def test_request_id_header_is_echoed_or_generated(self):
        response = self.client_admin.get("/healthz/", HTTP_X_REQUEST_ID="abc-123")
        self.assertEqual(response["X-Request-ID"], "abc-123")
        bad = self.client_admin.get("/healthz/", HTTP_X_REQUEST_ID="not valid!!")
        self.assertRegex(bad["X-Request-ID"], r"^[0-9a-f]{16}$")

    def test_database_outage_in_a_view_becomes_a_503_page_and_is_still_logged(self):
        with mock.patch("crm.ops.metrics.take_snapshot", side_effect=OperationalError("FATAL: too many connections for role")), \
                self.assertLogs("crm.request", "ERROR") as logs:
            response = self.client_admin.get("/ops/", **HTML)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response["Retry-After"], "30")
        self.assertIn(b"We", response.content)
        self.assertIn(b"Your data is protected.", response.content)
        self.assertNotIn(b"too many connections", response.content)                         # detail stays in the log
        self.assertTrue(any("database unavailable" in line for line in logs.output))
        self.assertTrue(response["X-Request-ID"])

    def test_unexpected_exception_gets_the_branded_500_without_internals(self):
        with mock.patch("crm.ops.metrics.take_snapshot", side_effect=RuntimeError("secret sql password=hunter2")):
            response = self.client_admin.get("/ops/", **HTML)
        self.assertEqual(response.status_code, 500)
        self.assertIn(b"Your data is protected.", response.content)
        self.assertNotIn(b"hunter2", response.content)
        self.assertNotIn(b"RuntimeError", response.content)
        self.assertIn(response["X-Request-ID"].encode(), response.content)                   # the reference shown is the logged id

    def test_handler500_is_wired(self):
        from kota_money import urls

        self.assertEqual(urls.handler500, "crm.error_views.server_error")

    def test_404_and_403_are_not_turned_into_server_busy_pages(self):
        missing = self.client_admin.get("/definitely/not/a/page/", **HTML)
        self.assertEqual(missing.status_code, 404)
        self.assertNotIn(b"little delay", missing.content)
        staff = Client()
        staff.force_login(self.staff)
        forbidden = staff.get("/ops/", **HTML)
        self.assertEqual(forbidden.status_code, 403)
        self.assertNotIn(b"little delay", forbidden.content)

    def test_other_database_errors_are_not_masked_as_busy(self):
        from django.db import IntegrityError

        with mock.patch("crm.ops.metrics.take_snapshot", side_effect=IntegrityError("duplicate key")):
            response = self.client_admin.get("/ops/", **HTML)
        self.assertEqual(response.status_code, 500)                                          # a real bug stays a 500
