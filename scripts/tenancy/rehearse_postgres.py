"""PostgreSQL migration rehearsal (LOCAL / STAGING ONLY).

    REHEARSAL_DATABASE_URL=postgres://user:pass@localhost:5432/gwx_stage python scripts/tenancy/rehearse_postgres.py [--rows 20000] [--report out.json]

SAFETY: refuses to run unless the host is localhost/127.0.0.1 AND the database name contains "stage", "rehearsal" or "gwx_". It DROPS and
recreates schema "public" of that database. It never reads DATABASE_URL (so a production URL in the shell is never touched).

Phases: build the PRE-tenancy schema -> seed a realistic dataset -> snapshot (counts, md5 per table ignoring organization_id, FK orphans,
unique-index list) -> apply every tenancy migration ONE AT A TIME with timing + verification -> constraint behaviour tests -> run the repo's
read-only validation SQL -> rollback one migration at a time and compare with the snapshot -> forward again -> pg_dump / drop / pg_restore and
compare checksums. Exit code 0 only if every check passes.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ["DJANGO_SETTINGS_MODULE"] = "kota_money.settings_test"
ap = argparse.ArgumentParser()
ap.add_argument("--rows", type=int, default=20000)
ap.add_argument("--report", default="")
args = ap.parse_args()

url = os.environ.get("REHEARSAL_DATABASE_URL", "")
u = urlparse(url)
if not url or u.hostname not in ("localhost", "127.0.0.1") or not any(k in (u.path or "") for k in ("stage", "rehearsal", "gwx_")):
    sys.exit("Refusing: set REHEARSAL_DATABASE_URL to a LOCAL database whose name contains stage/rehearsal/gwx_.")

import dj_database_url  # noqa: E402
import django  # noqa: E402
from django.conf import settings  # noqa: E402

settings.DATABASES["default"] = dj_database_url.parse(url)
django.setup()
from django.db import connection, transaction  # noqa: E402
from django.db.migrations.executor import MigrationExecutor  # noqa: E402

REPORT = {"steps": [], "checks": [], "timings": {}}
FAIL = []


def check(ok, msg):
    REPORT["checks"].append({"ok": bool(ok), "msg": msg})
    print(("PASS  " if ok else "FAIL  ") + msg)
    if not ok:
        FAIL.append(msg)


def timed(label, fn):
    t = time.perf_counter()
    out = fn()
    REPORT["timings"][label] = round(time.perf_counter() - t, 3)
    print(f"      [{label}: {REPORT['timings'][label]}s]")
    return out


def migrate(targets):
    ex = MigrationExecutor(connection)
    ex.loader.build_graph()
    ex.migrate(targets)
    if any(t[1] is None for t in targets):
        return None
    return MigrationExecutor(connection).loader.project_state(targets).apps


def q(sql, params=None):
    with connection.cursor() as c:
        c.execute(sql, params)
        return c.fetchall()


def reset_db():
    connection.close()
    with connection.cursor() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")


def tenant_tables():
    from django.apps import apps as real
    out = []
    for app in ("crm", "engage"):
        for m in real.get_app_config(app).get_models():
            if any(f.name == "organization" for f in m._meta.fields):
                out.append(m._meta.db_table)
    return sorted(out)


def user_tables(prefixes=("crm_", "engage_", "auth_user")):
    return sorted(r[0] for r in q("SELECT tablename FROM pg_tables WHERE schemaname='public'") if r[0].startswith(prefixes))


def snapshot(tables):
    snap = {}
    for t in tables:
        cols = sorted(r[0] for r in q("SELECT column_name FROM information_schema.columns WHERE table_name=%s AND column_name <> 'organization_id'", [t]))
        sel = ", ".join(f'"{c}"' for c in cols)
        cnt, h = q(f'SELECT count(*), md5(coalesce(string_agg(x::text, \',\' ORDER BY x.id), \'\')) FROM (SELECT {sel} FROM "{t}") x')[0] if "id" in cols else (q(f'SELECT count(*) FROM "{t}"')[0][0], "")
        snap[t] = (cnt, h)
    return snap


def fk_orphans():
    """Count rows whose FK points nowhere, for EVERY foreign key constraint in the public schema (explicit, not trusting the constraint)."""
    bad = {}
    rows = q("""SELECT c.conname, cl.relname, a.attname, fcl.relname, fa.attname
                FROM pg_constraint c JOIN pg_class cl ON cl.oid=c.conrelid JOIN pg_class fcl ON fcl.oid=c.confrelid
                JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=c.conkey[1]
                JOIN pg_attribute fa ON fa.attrelid=c.confrelid AND fa.attnum=c.confkey[1]
                JOIN pg_namespace n ON n.oid=cl.relnamespace WHERE c.contype='f' AND n.nspname='public' AND array_length(c.conkey,1)=1""")
    for name, t, col, ft, fcol in rows:
        n = q(f'SELECT count(*) FROM "{t}" x WHERE x."{col}" IS NOT NULL AND NOT EXISTS (SELECT 1 FROM "{ft}" y WHERE y."{fcol}" = x."{col}")')[0][0]
        if n:
            bad[name] = n
    return bad, len(rows)


def unique_indexes():
    """Unique indexes by DEFINITION (names are regenerated by Django when a unique constraint is re-created, so compare what they enforce)."""
    import re
    rows = q("SELECT tablename, indexdef FROM pg_indexes WHERE schemaname='public' AND indexdef ILIKE '%UNIQUE%' AND tablename ~ '^(crm|engage)_'")
    return sorted((t, re.sub(r"INDEX \S+ ON", "INDEX ON", d)) for t, d in rows)


def unique_names():
    return sorted(r[0] for r in q("SELECT indexname FROM pg_indexes WHERE schemaname='public' AND indexdef ILIKE '%UNIQUE%' AND tablename ~ '^(crm|engage)_'"))


def psql_file(path):
    p = urlparse(url)
    env = dict(os.environ, PGPASSWORD=p.password or "")
    r = subprocess.run(["psql", "-h", p.hostname, "-p", str(p.port or 5432), "-U", p.username, "-d", p.path.lstrip("/"), "-X", "-A", "-f", str(path)],
                       capture_output=True, text=True, env=env)
    return r.returncode, r.stdout, r.stderr


# ------------------------------------------------------------------ 1. build the pre-tenancy world and seed it
print("== 1. PRE-tenancy schema + seed (rows per big table: %d)" % args.rows)
reset_db()
PRE = [("crm", "0032_seed_webhook_configs"), ("engage", "0002_webhook_fanout")]
pre = timed("migrate_to_pre_tenancy", lambda: migrate(PRE))
User, Lead, Contact = pre.get_model("auth", "User"), pre.get_model("crm", "Lead"), pre.get_model("crm", "Contact")
Profile, Setting, Activity = pre.get_model("crm", "StaffProfile"), pre.get_model("crm", "Setting"), pre.get_model("crm", "Activity")
Assign, Audit, Segment, ContactSegment = (pre.get_model("crm", "AssignmentHistory"), pre.get_model("crm", "AuditLog"),
                                          pre.get_model("crm", "Segment"), pre.get_model("crm", "ContactSegment"))
Holiday, Attendance = pre.get_model("crm", "Holiday"), pre.get_model("crm", "Attendance")
from django.utils import timezone  # noqa: E402
from datetime import date, timedelta  # noqa: E402

N = args.rows


def seed():
    users = User.objects.bulk_create([User(username="owner", is_superuser=True, is_staff=True, is_active=True, password="x", email="o@x.t")] +
                                     [User(username=f"s{i}", is_active=True, password="x", email=f"s{i}@x.t") for i in range(60)])
    Profile.objects.bulk_create([Profile(user_id=u.pk, role="admin" if i == 0 else "staff", status="active") for i, u in enumerate(users)])
    ids = [u.pk for u in users]
    leads = Lead.objects.bulk_create([Lead(customer_name=f"Lead {i}", contact_number=f"9{i:09d}", assigned_to_id=ids[i % len(ids)]) for i in range(N)], batch_size=2000)
    contacts = Contact.objects.bulk_create([Contact(name=f"Contact {i}", phone=f"8{i:09d}") for i in range(N)], batch_size=2000)
    now = timezone.now()
    Activity.objects.bulk_create([Activity(lead_id=leads[i % N].pk, kind="note", message=f"n{i}") for i in range(N * 2)], batch_size=2000)
    Assign.objects.bulk_create([Assign(lead_id=leads[i].pk, action="assigned", to_user_id=ids[i % len(ids)]) for i in range(N)], batch_size=2000)
    Audit.objects.bulk_create([Audit(action="seed", summary=f"s{i}") for i in range(N)], batch_size=2000)
    seg = Segment.objects.create(name="Hot")
    ContactSegment.objects.bulk_create([ContactSegment(contact_id=contacts[i].pk, segment_id=seg.pk) for i in range(min(N, 5000))], batch_size=2000)
    Setting.objects.bulk_create([Setting(key=f"k{i}", value="v") for i in range(20)])
    Holiday.objects.create(name="H", start_date=date(2026, 1, 26), end_date=date(2026, 1, 26))
    Attendance.objects.bulk_create([Attendance(user_id=ids[i % 60], work_date=date(2026, 1, 1) + timedelta(days=i // 60), start_time=now) for i in range(600)])
    return len(leads)


with transaction.atomic():
    timed("seed", seed)
TABLES = user_tables()
before = snapshot(TABLES)
orph0, nfk = fk_orphans()
uniq0 = unique_indexes()
total_rows = sum(v[0] for v in before.values())
print(f"      seeded {total_rows} rows in {len(TABLES)} tables; {nfk} single-column FKs checked")
check(not orph0, f"PRE: no orphaned foreign keys ({nfk} FKs checked)")
REPORT["pre"] = {"rows": total_rows, "tables": len(TABLES), "lead_pks_md5": hashlib.md5(",".join(str(r[0]) for r in q("SELECT id FROM crm_lead ORDER BY id")).encode()).hexdigest()}
lead_md5 = REPORT["pre"]["lead_pks_md5"]

SQLDIR = ROOT / "docs" / "tenancy" / "sql"
rc, out_before, err = psql_file(SQLDIR / "01_pre_counts.sql")
check(rc == 0 and "crm_lead" in out_before, f"validation SQL 01_pre_counts runs on PostgreSQL (rc={rc})")
rc, _, err = psql_file(SQLDIR / "02_pre_checksums.sql")
check(rc == 0, f"validation SQL 02_pre_checksums runs on PostgreSQL (rc={rc}) {err[:120]}")
rc, o3, err = psql_file(SQLDIR / "03_relationship_integrity.sql")
check(rc == 0, f"validation SQL 03_relationship_integrity runs on PostgreSQL (rc={rc}) {err[:120]}")

# ------------------------------------------------------------------ 2. dump the PRE state (backup-restore proof later)
dump = Path("/tmp/gwx_pre_tenancy.dump")
pp = urlparse(url)
env = dict(os.environ, PGPASSWORD=pp.password or "")
base = ["-h", pp.hostname, "-p", str(pp.port or 5432), "-U", pp.username]
timed("pg_dump_pre", lambda: subprocess.run(["pg_dump", *base, "-Fc", "-f", str(dump), pp.path.lstrip("/")], env=env, check=True))
check(dump.exists() and dump.stat().st_size > 0, f"pg_dump backup of the PRE state written ({dump.stat().st_size} bytes)")

# ------------------------------------------------------------------ 3. migrate forward ONE migration at a time
print("== 2. forward, one migration at a time")
STEPS = [("tenancy", "0001_initial"), ("crm", "0033_tenancy_nullable_org"), ("engage", "0003_tenancy_nullable_org"),
         ("tenancy", "0002_backfill_growwex"), ("tenancy", "0003_platform_settings"), ("tenancy", "0004_unique_lead_prefix"), ("crm", "0034_tenancy_per_org_uniques"),
         ("engage", "0004_tenancy_per_org_uniques")]


def content_equal(tag):
    now_snap = snapshot(TABLES)
    diff = [t for t in TABLES if now_snap[t] != before[t]]
    check(not diff, f"after {tag}: row counts + per-table md5 (ignoring organization_id) identical" + (f" DIFF {diff[:5]}" if diff else ""))


for app, name in STEPS:
    timed(f"forward_{app}_{name}", lambda a=app, n=name: migrate([(a, n)]))
    content_equal(f"{app}.{name}")
    o, n_fk = fk_orphans()
    check(not o, f"after {app}.{name}: no orphaned foreign keys ({n_fk} checked)")
    if name == "0002_backfill_growwex":
        tt = tenant_tables()
        nulls = {t: q(f'SELECT count(*) FROM "{t}" WHERE organization_id IS NULL')[0][0] for t in tt}
        check(not any(nulls.values()), f"after backfill: 0 NULL organization_id across {len(tt)} tenant tables")
        per_org = {t: q(f'SELECT count(*) FROM "{t}" WHERE organization_id = (SELECT id FROM tenancy_organization WHERE slug=%s)', ["growwex"])[0][0] for t in tt}
        check(all(per_org[t] == before[t][0] for t in tt), "after backfill: every row of every tenant table belongs to Growwex (counts equal the PRE counts)")
        check(q("SELECT lead_prefix FROM tenancy_organization WHERE slug='growwex'")[0][0] == "KM", "Growwex lead prefix is KM")
        check(q("SELECT count(*) FROM auth_user u WHERE NOT EXISTS (SELECT 1 FROM tenancy_organizationmembership m WHERE m.user_id=u.id AND m.is_active)")[0][0] == 0,
              "every existing user has an active membership")
        check(q("SELECT count(*) FROM tenancy_platformowner")[0][0] == 1, "the single existing superuser is the Platform Owner (no lockout)")
        check(hashlib.md5(",".join(str(r[0]) for r in q("SELECT id FROM crm_lead ORDER BY id")).encode()).hexdigest() == lead_md5, "lead primary keys unchanged (KM-<pk> ids preserved)")
        rc, o4, err = psql_file(SQLDIR / "04_post_backfill_checks.sql")
        import re as _re
        counts = [int(x) for x in _re.findall(r"\((\d+) rows?\)", o4)]
        check(rc == 0 and counts and all(c == 0 for c in counts),
              f"validation SQL 04_post_backfill_checks: {len(counts)} queries, all return 0 rows (violations: {sum(counts)}; rc={rc})")

# ------------------------------------------------------------------ 4. constraint behaviour (0034 / 0004)
print("== 3. per-organisation unique constraints")
uniq1 = unique_indexes()
dropped = sorted(set(uniq0) - set(uniq1))
added = sorted(set(uniq1) - set(uniq0))
print("      dropped global unique indexes:", [i[1][:90] for i in dropped])
print("      added per-org unique indexes:", [i[1][:110] for i in added])
check(len(dropped) >= 9 and len(added) >= 9, f"0034/0004 replaced global unique indexes with per-organisation ones ({len(dropped)} dropped, {len(added)} added)")
from django.db import IntegrityError  # noqa: E402
Org = None
with connection.cursor() as c:
    c.execute("INSERT INTO tenancy_organization (name, org_code, slug, lead_prefix, status, logo, contact_person, email, phone, address, industry, created_at, suspended_reason) "
              "VALUES ('Second','ORG-REHEARSE','second','SC','active','','','','','','', now(), '') RETURNING id")
    org2 = c.fetchone()[0]
    gw = q("SELECT id FROM tenancy_organization WHERE slug='growwex'")[0][0]
    c.execute("SELECT key FROM crm_role WHERE organization_id=%s LIMIT 1", [gw])
    key = c.fetchone()[0]
    c.execute("SELECT name FROM crm_setting WHERE false") if False else None
try:
    with transaction.atomic(), connection.cursor() as c:
        c.execute("INSERT INTO crm_setting (key, value, updated_at, organization_id) VALUES ('shared_key','a',now(),%s)", [gw])
        c.execute("INSERT INTO crm_setting (key, value, updated_at, organization_id) VALUES ('shared_key','b',now(),%s)", [org2])
    check(True, "two organisations may now hold a Setting with the same key")
except IntegrityError as e:
    check(False, f"two organisations may now hold a Setting with the same key: {e}")
try:
    with transaction.atomic(), connection.cursor() as c:
        c.execute("INSERT INTO crm_setting (key, value, updated_at, organization_id) VALUES ('shared_key','dup',now(),%s)", [gw])
    check(False, "the same organisation may NOT hold a duplicate key (constraint did not fire)")
except IntegrityError:
    check(True, "the same organisation still cannot hold a duplicate Setting key")

# rollback of 0034 must fail loudly while two organisations share a value, and leave the schema intact
try:
    migrate([("crm", "0033_tenancy_nullable_org")])
    check(False, "reverse of crm 0034 should FAIL while two organisations share a Setting key")
except Exception as e:  # noqa: BLE001
    check(True, f"reverse of crm 0034 fails loudly when organisations share a value ({type(e).__name__}); nothing half-applied")
connection.close()
check(set(unique_indexes()) == set(uniq1), "after the refused reverse the per-organisation indexes are still in place (no partial state)")
with connection.cursor() as c:
    c.execute("DELETE FROM crm_setting WHERE key='shared_key'")
    c.execute("DELETE FROM tenancy_organization WHERE id=%s", [org2])

# ------------------------------------------------------------------ 5. rollback one migration at a time
print("== 4. rollback, one migration at a time")

# crm 0034 / engage 0004 reverse first (their targets are the previous migration of the same app)
timed("reverse_engage_0004", lambda: migrate([("engage", "0003_tenancy_nullable_org")]))
timed("reverse_crm_0034", lambda: migrate([("crm", "0033_tenancy_nullable_org")]))
check(set(unique_indexes()) == set(uniq0), "after reversing 0034/0004 the ORIGINAL global unique indexes are back")
timed("reverse_tenancy_0004", lambda: migrate([("tenancy", "0003_platform_settings")]))
timed("reverse_tenancy_0003", lambda: migrate([("tenancy", "0002_backfill_growwex")]))
timed("reverse_tenancy_0002", lambda: migrate([("tenancy", "0001_initial")]))
check(q("SELECT count(*) FROM tenancy_organization")[0][0] == 0, "backfill reversed: no organisation rows left")
timed("reverse_engage_0003", lambda: migrate([("engage", "0002_webhook_fanout")]))
timed("reverse_crm_0033", lambda: migrate([("crm", "0032_seed_webhook_configs")]))
timed("reverse_tenancy_0001", lambda: migrate([("tenancy", None)]))
check(not any(r[0] == "tenancy_organization" for r in q("SELECT tablename FROM pg_tables WHERE schemaname='public'")), "tenancy tables dropped by the full reverse")
connection.close()
rolled = snapshot(TABLES)
diff = [t for t in TABLES if rolled[t] != before[t]]
check(not diff, "FULL ROLLBACK: every table's row count and md5 equals the PRE snapshot" + (f" DIFF {diff[:5]}" if diff else ""))
check(set(unique_indexes()) == set(uniq0), "FULL ROLLBACK: unique indexes equal the PRE set")

# ------------------------------------------------------------------ 6. forward again, then restore-from-backup proof
print("== 5. forward again (idempotency) and backup restore")
timed("forward_all_again", lambda: migrate([(a, n) for a, n in STEPS]))
content_equal("re-apply of all tenancy migrations")
connection.close()
reset_db()
connection.close()
timed("pg_restore_pre", lambda: subprocess.run(["pg_restore", *base, "-d", pp.path.lstrip("/"), "--no-owner", str(dump)], env=env, check=True))
restored = snapshot(TABLES)
diff = [t for t in TABLES if restored[t] != before[t]]
check(not diff, "BACKUP RESTORE: dropping the database and restoring the pre-tenancy pg_dump reproduces every table exactly" + (f" DIFF {diff[:5]}" if diff else ""))
connection.close()
timed("forward_after_restore", lambda: migrate([(a, n) for a, n in STEPS]))
content_equal("migrating the RESTORED database forward")

REPORT["result"] = "ALL PASS" if not FAIL else f"{len(FAIL)} FAILURE(S)"
REPORT["failures"] = FAIL
if args.report:
    Path(args.report).write_text(json.dumps(REPORT, indent=2, default=str))
print("\nRESULT:", REPORT["result"])
sys.exit(1 if FAIL else 0)
