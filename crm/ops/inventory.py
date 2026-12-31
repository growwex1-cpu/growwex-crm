"""
Application inventory for change/feature discovery.

It does NOT watch git or deploy anything. It describes what the code base currently contains (routes with their workload
class, models, management commands, cache namespaces, dependencies) so a CI step or a person can compare it with a stored
baseline (`crm/ops/baseline.json`) after a change. Anything new or unclassified is reported and keeps the SAFE default
policy (INTERACTIVE: never deferred) until a person classifies it. Nothing here modifies code, runs migrations or deploys.
"""
import json
import pathlib
import re

from django.apps import apps
from django.conf import settings

from . import workload

BASELINE_PATH = pathlib.Path(__file__).with_name("baseline.json")


def _route_names():
    """Every NAMED route reachable from the root URLconf (crm AND engage), except Django's own admin site."""
    import importlib

    root = importlib.import_module(settings.ROOT_URLCONF)
    out = []

    def walk(patterns, prefix=""):
        for p in patterns:
            route = prefix + str(p.pattern)
            if hasattr(p, "url_patterns"):
                if route.startswith("admin/"):
                    continue                      # django.contrib.admin: not part of the application inventory
                walk(p.url_patterns, route)
            elif getattr(p, "name", None):
                cb = p.callback
                out.append({"name": p.name, "route": route, "view": f"{cb.__module__}.{getattr(cb, '__name__', '?')}"})

    walk(root.urlpatterns)
    return out


APP_LABELS = ("crm", "engage")          # the project's own apps (inventory ignores Django / third-party apps)


def _management_commands():
    out = set()
    for label in APP_LABELS:
        try:
            base = pathlib.Path(apps.get_app_config(label).path) / "management" / "commands"
        except LookupError:
            continue
        out.update(p.stem for p in base.glob("*.py") if not p.name.startswith("_"))
    return sorted(out)


def _dependencies():
    req = pathlib.Path(settings.BASE_DIR) / "requirements.txt"
    if not req.exists():
        return []
    return sorted(re.split(r"[<>=!~ ]", line.strip(), maxsplit=1)[0].lower()
                  for line in req.read_text(encoding="utf-8").splitlines() if line.strip() and not line.startswith("#"))


def build():
    from .. import cache_utils

    routes = _route_names()
    for r in routes:
        r["class"] = workload.classify(r["name"], "GET")
        r["explicitly_classified"] = r["name"] in workload.classified_names()
    return {
        "routes": sorted(routes, key=lambda r: r["name"]),
        "unclassified_routes": sorted(r["name"] for r in routes if not r["explicitly_classified"]),
        "models": sorted(f"{m._meta.label_lower}:{len(m._meta.get_fields())}" for label in APP_LABELS
                         if apps.is_installed(label) for m in apps.get_app_config(label).get_models()),
        "management_commands": _management_commands(),
        "cache_namespaces": sorted(set(cache_utils.REPORT_NAMESPACES) | set(cache_utils.STATS)),
        "dependencies": _dependencies(),
    }


def diff(baseline, current):
    """What changed since the baseline (added/removed), per section."""
    out = {}
    for key, ident in (("routes", lambda r: r["name"]), ("models", str), ("management_commands", str),
                       ("cache_namespaces", str), ("dependencies", str)):
        old = {ident(x) for x in baseline.get(key, [])}
        new = {ident(x) for x in current.get(key, [])}
        if new - old or old - new:
            out[key] = {"added": sorted(new - old), "removed": sorted(old - new)}
    return out


def load_baseline(path=None):
    p = pathlib.Path(path) if path else BASELINE_PATH
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))
