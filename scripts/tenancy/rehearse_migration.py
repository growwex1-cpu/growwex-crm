"""Rehearse the tenancy migrations on a THROW-AWAY SQLite file (never a real database).

    DJANGO_SETTINGS_MODULE=kota_money.settings_test python scripts/tenancy/rehearse_migration.py

Steps: migrate to the pre-tenancy state -> insert real-shaped rows -> record counts + per-row fingerprints ->
migrate forward -> verify (counts equal, fingerprints equal ignoring organization_id, 0 NULL organizations, 0 users
without membership, PKs unchanged) -> migrate BACKWARDS -> verify again -> migrate forward AGAIN (idempotent).
Exit code 0 only when every check passes.
"""
import hashlib
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "kota_money.settings_test")
import django  # noqa: E402
from django.conf import settings  # noqa: E402

TMP = Path(tempfile.mkdtemp()) / "rehearsal.sqlite3"
settings.DATABASES["default"]["NAME"] = str(TMP)
django.setup()

from django.db import connection  # noqa: E402
from django.db.migrations.executor import MigrationExecutor  # noqa: E402

PRE = [("crm", "0032_seed_webhook_configs"), ("engage", "0002_webhook_fanout")]
POST = [("tenancy", "0002_backfill_growwex"), ("crm", "0034_tenancy_per_org_uniques"), ("engage", "0004_tenancy_per_org_uniques")]
failures = []


def check(ok, msg):
    print(("PASS  " if ok else "FAIL  ") + msg)
    if not ok:
        failures.append(msg)


def migrate(targets):
    ex = MigrationExecutor(connection)
    ex.loader.build_graph()
    ex.migrate(targets)
    if any(t[1] is None for t in targets):
        return None
    return MigrationExecutor(connection).loader.project_state(targets).apps


def tenant_tables():
    from django.apps import apps as real
    out = []
    for app in ("crm", "engage"):
        for m in real.get_app_config(app).get_models():
            if any(f.name == "organization" for f in m._meta.fields):
                out.append(m._meta.db_table)
    return sorted(out)


def snapshot(tables):
    """{table: (count, fingerprint)} where the fingerprint ignores organization_id."""
    snap = {}
    with connection.cursor() as c:
        for t in tables + ["auth_user"]:
            c.execute(f'PRAGMA table_info("{t}")')
            cols = sorted(r[1] for r in c.fetchall() if r[1] != "organization_id")
            c.execute(f'SELECT {", ".join(chr(34)+x+chr(34) for x in cols)} FROM "{t}" ORDER BY id')
            rows = c.fetchall()
            h = hashlib.sha256(repr(rows).encode()).hexdigest()
            snap[t] = (len(rows), h)
    return snap


# 1. pre-tenancy schema, then seed
pre_apps = migrate(PRE)
User = pre_apps.get_model("auth", "User")
Lead = pre_apps.get_model("crm", "Lead")
Contact = pre_apps.get_model("crm", "Contact")
Setting = pre_apps.get_model("crm", "Setting")
Role = pre_apps.get_model("crm", "Role")
admin = User.objects.create(username="owner", is_superuser=True, is_staff=True, is_active=True)
staff = [User.objects.create(username=f"staff{i}", is_active=True) for i in range(5)]
for i in range(40):
    Lead.objects.create(customer_name=f"Lead {i}", contact_number=f"90000{i:05d}", assigned_to_id=staff[i % 5].pk)
for i in range(25):
    Contact.objects.create(name=f"Contact {i}", phone=f"80000{i:05d}")
Setting.objects.create(key="rehearsal_key", value="v")
tables = tenant_tables()
lead_pks_before = list(Lead.objects.order_by("pk").values_list("pk", flat=True))
before = snapshot(tables)
print(f"Seeded {sum(v[0] for v in before.values())} rows across {len(tables)} tenant tables")

# 2. forward
migrate(POST)
after = snapshot(tables)
check(before == after, "row counts and content fingerprints identical after forward migration" + "".join(f" [diff:{t} {before[t]} vs {after[t]}]" for t in before if before[t] != after[t]))
with connection.cursor() as c:
    nulls = 0
    for t in tables:
        c.execute(f'SELECT COUNT(*) FROM "{t}" WHERE organization_id IS NULL')
        nulls += c.fetchone()[0]
    check(nulls == 0, f"0 rows with NULL organization_id across {len(tables)} tables (found {nulls})")
    c.execute("SELECT id, lead_prefix, name FROM tenancy_organization")
    orgs = c.fetchall()
    check(len(orgs) == 1 and orgs[0][1] == "KM" and orgs[0][2] == "Growwex", f"exactly one org Growwex with KM prefix: {orgs}")
    c.execute("SELECT COUNT(*) FROM auth_user WHERE id NOT IN (SELECT user_id FROM tenancy_organizationmembership WHERE is_active=1)")
    check(c.fetchone()[0] == 0, "every user has an active membership")
    c.execute("SELECT COUNT(*) FROM tenancy_platformowner")
    check(c.fetchone()[0] == 1, "the single existing superuser became the PlatformOwner")
    c.execute("SELECT id FROM crm_lead ORDER BY id")
    check([r[0] for r in c.fetchall()] == lead_pks_before, "lead primary keys unchanged")

# 3. rollback
migrate(PRE + [("tenancy", None)])
rolled = snapshot([t for t in tables])  # organization_id column no longer exists -> fingerprint covers all columns
check({t: v for t, v in rolled.items()} == before, "after BACKWARD migration data equals the pre-migration snapshot")

# 4. forward again (idempotent / resumable)
migrate(POST)
again = snapshot(tables)
check(again == before, "re-applying forward after rollback keeps data identical (idempotent)")
print("\nRESULT:", "ALL PASS" if not failures else f"{len(failures)} FAILURE(S)")
sys.exit(1 if failures else 0)
