"""
Run:  python manage.py test crm.tests_migrations_upgrade --settings=kota_money.settings_test

Runs the REAL migrations 0027 -> 0028 -> 0029 -> 0030 on a throw-away test database that is first filled with
"pre-upgrade" data, and checks nothing existing is lost, rewritten or auto-verified. (Never touches a real database:
Django's test runner creates its own.)
"""
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase


class UpgradeKeepsExistingData(TransactionTestCase):
    before = [("crm", "0027_engage_permissions")]
    after_schema = [("crm", "0028_requirements_and_auth_tokens")]
    after_seed = [("crm", "0029_seed_requirements_backfill")]
    final = [("crm", "0030_requirements_credentials_permissions")]

    def migrate(self, targets):
        executor = MigrationExecutor(connection)
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def setUp(self):
        old = self.migrate(self.before)
        User, Profile, Lead = old.get_model("auth", "User"), old.get_model("crm", "StaffProfile"), old.get_model("crm", "Lead")
        self.user = User.objects.create(username="legacy@kota.test", email="legacy@kota.test")
        Profile.objects.create(user=self.user, role="staff", status="active")
        base = dict(form_date="2026-09-01", work_profile="Salaried", income="1", loan_amount="250000.00", bank_calling="HDFC", status="processing")
        self.matched = Lead.objects.create(customer_name="A", contact_number="9000000001", requirement="Home loan", **base).pk
        self.free = Lead.objects.create(customer_name="B", contact_number="9000000002", requirement="Some old text", **base).pk

    def tearDown(self):
        self.migrate([("crm", self.final[0][1])])        # leave the test DB at the latest state for the next test

    def test_data_is_preserved_leads_link_by_exact_name_and_no_email_is_verified(self):
        self.migrate(self.after_schema)
        apps = self.migrate(self.after_seed)
        Lead, Profile = apps.get_model("crm", "Lead"), apps.get_model("crm", "StaffProfile")
        matched, free = Lead.objects.get(pk=self.matched), Lead.objects.get(pk=self.free)
        self.assertEqual(matched.requirement, "Home loan")                      # text untouched
        self.assertEqual(matched.requirement_ref.name, "Home Loan")
        self.assertEqual(str(matched.loan_amount), "250000.00")
        self.assertEqual(matched.bank_calling, "HDFC")
        self.assertIsNone(free.requirement_ref)
        self.assertEqual(free.requirement, "Some old text")
        self.assertFalse(Profile.objects.get(user_id=self.user.pk).email_verified)   # ownership was never established
        self.assertEqual(apps.get_model("crm", "RequirementCategory").objects.count(), 6)

    def test_full_forward_then_backward_to_0027_keeps_the_original_columns(self):
        self.migrate(self.final)
        apps = self.migrate(self.before)
        Lead = apps.get_model("crm", "Lead")
        self.assertEqual(Lead.objects.get(pk=self.matched).requirement, "Home loan")
        self.assertEqual(Lead.objects.count(), 2)
