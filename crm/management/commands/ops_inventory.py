"""
Inventory the application and compare it with a stored baseline (change / new-feature discovery for CI).

    python manage.py ops_inventory                          # print the inventory as JSON
    python manage.py ops_inventory --write crm/ops/baseline.json     # (re)create the baseline after a VERIFIED release
    python manage.py ops_inventory --check                  # exit code 1 if routes are unclassified or differ from the baseline

It only reads the code base. It never changes code, runs migrations or deploys.
"""
import json

from django.core.management.base import BaseCommand, CommandError

from crm.ops import inventory
from tenancy.commands import platform_command


@platform_command
class Command(BaseCommand):
    help = "Inventory routes/models/commands/caches/dependencies and compare with the baseline."

    def add_arguments(self, parser):
        parser.add_argument("--write", metavar="PATH", help="Write the inventory as the new baseline.")
        parser.add_argument("--baseline", metavar="PATH", help="Baseline to compare with (default crm/ops/baseline.json).")
        parser.add_argument("--check", action="store_true", help="Fail when something is unclassified or differs.")

    def handle(self, *args, **opts):
        current = inventory.build()
        if opts["write"]:
            with open(opts["write"], "w", encoding="utf-8") as fh:
                json.dump(current, fh, indent=1, sort_keys=True)
            self.stdout.write(f"Baseline written to {opts['write']}")
            return
        baseline = inventory.load_baseline(opts["baseline"])
        changes = inventory.diff(baseline, current) if baseline else None
        self.stdout.write(json.dumps({"summary": {"routes": len(current["routes"]), "models": len(current["models"]),
                                                  "unclassified_routes": current["unclassified_routes"],
                                                  "baseline_found": baseline is not None, "changes": changes}}, indent=1))
        if opts["check"]:
            problems = []
            if current["unclassified_routes"]:
                problems.append("unclassified routes (they keep the safe default; classify them in crm/ops/workload.py): "
                                + ", ".join(current["unclassified_routes"]))
            if changes:
                problems.append("differences from the baseline: " + ", ".join(sorted(changes)))
            if problems:
                raise CommandError("; ".join(problems))
