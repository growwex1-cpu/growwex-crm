"""Test runner that lets the LEGACY single-company suites run unchanged under TENANCY_MODE=enforce.

With ``TENANCY_TEST_DEFAULT_ORG=True`` every test class runs inside the Growwex organisation context, exactly like a real
Growwex request would. Users created inside that context get a Growwex membership (tenancy.signals). New tenancy tests set
their own organisations explicitly with ``organization_context`` and are unaffected by this default.
"""
from django.conf import settings
from django.test import TestCase, TransactionTestCase
from django.test.runner import DiscoverRunner

_patched = False


def _default_org():
    from tenancy.models import Organization
    org, _ = Organization.objects.get_or_create(slug="growwex", defaults={"name": "Growwex", "lead_prefix": "KM"})
    return org


def _patch():
    global _patched
    if _patched:
        return
    _patched = True
    from tenancy.context import reset_current_org, set_current_org

    for base in (TransactionTestCase, TestCase):
        orig_up, orig_down = base.__dict__.get("setUpClass"), base.__dict__.get("tearDownClass")
        if orig_up is None:
            continue

        def make(orig_up=orig_up, orig_down=orig_down, base=base):
            def setUpClass(cls):
                cls._tn_token = None
                if getattr(settings, "TENANCY_TEST_DEFAULT_ORG", False) and not getattr(cls, "tenancy_no_default_org", False):
                    from django.db import connections
                    # the org row lives outside the class-level atomic so it is never rolled back mid-class
                    org = _default_org()
                    cls._tn_token = set_current_org(org)
                orig_up.__func__(cls)

            def tearDownClass(cls):
                try:
                    orig_down.__func__(cls)
                finally:
                    tok = getattr(cls, "_tn_token", None)
                    if tok is not None:
                        reset_current_org(tok)
                        cls._tn_token = None
                    set_current_org(None)      # nothing may leak into the next test class (flush hooks re-set the context)
            return classmethod(setUpClass), classmethod(tearDownClass)

        up, down = make()
        base.setUpClass = up
        base.tearDownClass = down

    # TransactionTestCase flushes the database after each test (Growwex disappears and post_migrate sees no organisation):
    # re-create it and the default roles after every flush so legacy tests see the same world a real request does.
    orig_td = TransactionTestCase._fixture_teardown

    def _fixture_teardown(self):
        orig_td(self)
        if (getattr(settings, "TENANCY_TEST_DEFAULT_ORG", False) and not getattr(type(self), "tenancy_no_default_org", False)
                and not issubclass(type(self), TestCase)):
            from django.db.utils import DatabaseError
            from crm import rbac
            try:
                org = _default_org()
                set_current_org(org)
                rbac.ensure_default_roles(org)
            except DatabaseError:        # SQLite raises OperationalError, PostgreSQL ProgrammingError
                pass   # a migration test left the schema below the tenancy columns; the next migrate re-seeds

    TransactionTestCase._fixture_teardown = _fixture_teardown


class TenantAwareRunner(DiscoverRunner):
    def setup_test_environment(self, **kw):
        super().setup_test_environment(**kw)
        _patch()
