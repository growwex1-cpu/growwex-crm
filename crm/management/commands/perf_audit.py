"""
READ-ONLY performance audit of the real pages: query count, DB time, wall time, response size and repeated-query
(N+1) suspects for each key page, using Django's test client (no network, no browser).

    python manage.py perf_audit --user admin_username [--runs 5] [--explain] [--json out.json]

Run it against a STAGING COPY of production data (never production): it only issues GET requests, but dashboards and
lists are heavy on a big table. The numbers are the "before/after" evidence: run it on v2 and on this version.
"""
import json
import re
import statistics
import time

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext, override_settings
from django.urls import NoReverseMatch, reverse
from tenancy.commands import platform_command

_NUM = re.compile(r"\b\d+\b|'[^']*'")


def _shape(sql):
    return _NUM.sub("?", sql)[:300]


@platform_command
class Command(BaseCommand):
    help = "Read-only per-page query count / time audit (run on a staging copy)."

    def add_arguments(self, parser):
        parser.add_argument("--user", required=True, help="username to sign in as (use an admin to include admin-only cards)")
        parser.add_argument("--runs", type=int, default=5)
        parser.add_argument("--explain", action="store_true", help="EXPLAIN the 3 slowest SELECTs of each page (plain EXPLAIN, no ANALYZE)")
        parser.add_argument("--json", dest="json_path")

    def pages(self):
        def url(name, *a):
            try:
                return reverse(name, args=a)
            except NoReverseMatch:
                return None
        fetch = {"HTTP_X_REQUESTED_WITH": "fetch"}
        return [
            ("dashboard", url("dashboard"), {}),
            ("dashboard widget: recent_imports", url("dashboard_widget", "recent_imports"), fetch),
            ("dashboard widget: recent_transfers", url("dashboard_widget", "recent_transfers"), fetch),
            ("all leads (page 1)", url("all_leads"), {}),
            ("all leads (load-more rows, page 2)", (url("all_leads") or "") + "?page=2&rows=1", fetch),
            ("my leads", url("my_leads"), {}),
            ("contacts (page 1)", url("contacts"), {}),
            ("contacts (load-more rows, page 2)", (url("contacts") or "") + "?page=2&rows=1", fetch),
            ("create lead form", url("lead_create"), {}),
        ]

    def handle(self, *args, **opts):
        User = get_user_model()
        user = User.objects.filter(username=opts["user"], is_active=True).first()
        if user is None:
            raise CommandError("No active user with that username.")
        results = []
        with override_settings(ALLOWED_HOSTS=["*"]):
            client = Client()
            client.force_login(user)
            for name, path, extra in self.pages():
                if not path:
                    continue
                walls, dbs, counts, sizes, status, repeated, slow = [], [], [], [], None, 0, []
                for _ in range(max(1, opts["runs"])):
                    with CaptureQueriesContext(connection) as ctx:
                        t0 = time.perf_counter()
                        resp = client.get(path, secure=True, **extra)
                        wall = (time.perf_counter() - t0) * 1000
                    status = resp.status_code
                    walls.append(wall); counts.append(len(ctx.captured_queries)); sizes.append(len(resp.content))
                    dbs.append(sum(float(q["time"]) for q in ctx.captured_queries) * 1000)
                    shapes = {}
                    for q in ctx.captured_queries:
                        shapes[_shape(q["sql"])] = shapes.get(_shape(q["sql"]), 0) + 1
                    repeated = max(repeated, max(shapes.values(), default=0))
                    slow = sorted(ctx.captured_queries, key=lambda q: -float(q["time"]))[:3]
                row = {"page": name, "path": path, "status": status, "queries": counts[-1], "db_ms": round(statistics.median(dbs), 1),
                       "wall_ms_median": round(statistics.median(walls), 1), "wall_ms_max": round(max(walls), 1),
                       "bytes": sizes[-1], "most_repeated_query": repeated}
                if opts["explain"] and connection.vendor == "postgresql":
                    row["explain"] = []
                    with connection.cursor() as cur:
                        for q in slow:
                            if q["sql"].lstrip().upper().startswith("SELECT"):
                                try:
                                    cur.execute("EXPLAIN " + q["sql"])
                                    row["explain"].append({"sql": q["sql"][:200], "plan": [r[0] for r in cur.fetchall()][:12]})
                                except Exception as exc:  # noqa: BLE001 - parameters are inlined by Django's debug capture
                                    row["explain"].append({"sql": q["sql"][:200], "error": str(exc)[:120]})
                results.append(row)
        self.stdout.write(f"{'page':<42}{'status':>7}{'queries':>9}{'db ms':>9}{'wall ms':>9}{'KB':>7}{'max repeat':>12}")
        for r in results:
            flag = "  <-- possible N+1" if r["most_repeated_query"] >= 8 else ""
            self.stdout.write(f"{r['page']:<42}{r['status']:>7}{r['queries']:>9}{r['db_ms']:>9}{r['wall_ms_median']:>9}{r['bytes'] // 1024:>7}{r['most_repeated_query']:>12}{flag}")
        if opts["json_path"]:
            with open(opts["json_path"], "w", encoding="utf-8") as fh:
                json.dump({"database": connection.vendor, "debug": settings.DEBUG, "results": results}, fh, indent=2, default=str)
            self.stdout.write(f"written {opts['json_path']}")
