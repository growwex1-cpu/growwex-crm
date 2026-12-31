"""End-to-end smoke: an EXISTING Kota Money / Growwex database, migrated, keeps working in TENANCY_MODE=enforce.

Builds a throw-away SQLite file at the pre-tenancy schema, seeds an admin + staff + leads + contacts (primary keys kept), applies the
tenancy migrations, then drives the REAL application over HTTP with no test-runner help (no default context): sign in, dashboard,
lists, lead detail, search by the unchanged KM-<id>, staff list, export, a new lead (gets KM prefix + Growwex org), the n8n key path.
    python scripts/tenancy/smoke_existing_growwex.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ["DJANGO_SETTINGS_MODULE"] = "kota_money.settings_test"
os.environ["TENANCY_MODE"] = "enforce"
import django  # noqa: E402
from django.conf import settings  # noqa: E402

settings.DATABASES["default"]["NAME"] = str(Path(tempfile.mkdtemp()) / "smoke.sqlite3")
django.setup()
from django.db import connection  # noqa: E402
from django.db.migrations.executor import MigrationExecutor  # noqa: E402

failures = []


def check(ok, msg):
    print(("PASS  " if ok else "FAIL  ") + msg)
    if not ok:
        failures.append(msg)


def migrate(targets):
    ex = MigrationExecutor(connection)
    ex.loader.build_graph()
    ex.migrate(targets)
    return MigrationExecutor(connection).loader.project_state(targets).apps


pre = migrate([("crm", "0032_seed_webhook_configs"), ("engage", "0002_webhook_fanout")])
User, Lead, Contact, Profile = (pre.get_model("auth", "User"), pre.get_model("crm", "Lead"), pre.get_model("crm", "Contact"),
                                pre.get_model("crm", "StaffProfile"))
from django.contrib.auth.hashers import make_password  # noqa: E402

owner = User.objects.create(username="owner", email="owner@km.test", is_superuser=True, is_staff=True, is_active=True, password=make_password("pw-Owner-1!"))
admin = User.objects.create(username="admin1", email="admin1@km.test", is_active=True, password=make_password("pw-Admin-1!"))
Profile.objects.create(user_id=owner.pk, role="admin", status="active")
Profile.objects.create(user_id=admin.pk, role="admin", status="active")
lead_ids = [Lead.objects.create(customer_name=f"Old Lead {i}", contact_number=f"9{i:09d}", assigned_to_id=admin.pk).pk for i in range(1, 31)]
Contact.objects.create(name="Old Contact", phone="9876500000")

ex = MigrationExecutor(connection)
ex.migrate(ex.loader.graph.leaf_nodes())        # everything else a real deploy applies (sessions, admin, tenancy, ...)
import crm.rbac as rbac  # noqa: E402
from django.test import Client  # noqa: E402
from django.urls import reverse  # noqa: E402
from tenancy.context import platform_scope  # noqa: E402
from tenancy.models import Organization  # noqa: E402

with platform_scope():
    gw = Organization.objects.get(slug="growwex")
    rbac.ensure_default_roles(gw)           # what `migrate`'s post_migrate hook does on a real deploy

c = Client()
check(c.login(username="admin1", password="pw-Admin-1!"), "existing admin signs in with the existing password")
for name in ("dashboard", "all_leads", "contacts", "staff_list", "reports", "settings_page"):
    r = c.get(reverse(name))
    check(r.status_code == 200, f"GET {name} -> {r.status_code}")
body = c.get(reverse("all_leads")).content.decode()
check(f"KM-{lead_ids[0]}" in body or f"/leads/{lead_ids[0]}/" in body, "old leads are listed with their original ids")
r = c.get(reverse("lead_detail", args=[lead_ids[0]]))
check(r.status_code == 200 and f"KM-{lead_ids[0]}" in r.content.decode(), f"lead detail shows KM-{lead_ids[0]} (prefix preserved)")
r = c.get(reverse("all_leads"), {"q": f"KM-{lead_ids[1]}"})
check(f"/leads/{lead_ids[1]}/" in r.content.decode(), "search by the unchanged KM-<id> still finds the lead")
check(c.get("/platform/").status_code == 404, "an organisation admin cannot open the platform console")
check(c.get("/admin/").status_code in (302, 403, 404), "an organisation admin cannot open /admin/")

o = Client()
check(o.login(username="owner", password="pw-Owner-1!"), "the exclusive Super Admin signs in")
check(o.get("/platform/").status_code == 200, "...and the migration made them the Platform Owner (console opens)")
check(o.get("/admin/").status_code == 200, "...and Django admin opens for them (no lockout)")

from tenancy.apikeys import org_from_api_key  # noqa: E402
from django.test import override_settings  # noqa: E402

with override_settings(N8N_API_KEY="legacy-n8n-key"):
    r = Client().post(reverse("api_lead_create"), data=json.dumps({"customer_name": "Via n8n", "contact_number": "9555500000", "work_profile": "S",
                                                                     "income": "1", "requirement": "Home Loan", "loan_amount": 1, "bank_calling": "x"}),
                      content_type="application/json", HTTP_X_N8N_API_KEY="legacy-n8n-key")
    check(r.status_code == 201, f"the legacy n8n key still creates leads ({r.status_code})")
from crm.models import Lead as L  # noqa: E402

with platform_scope():
    new = L.objects.get(contact_number="9555500000")
check(new.organization_id == gw.pk and new.display_id.startswith("KM-"), f"the new lead belongs to Growwex and is {new.display_id}")
with platform_scope():
    check(L.objects.count() == 31 and L.objects.filter(organization__isnull=True).count() == 0, "31 leads, none without an organisation")
print("\nRESULT:", "ALL PASS" if not failures else f"{len(failures)} FAILURE(S)")
sys.exit(1 if failures else 0)
