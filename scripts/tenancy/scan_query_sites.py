#!/usr/bin/env python3
"""
Read-only static inventory of every place the CRM touches tenant data. Needs no Django, no database, changes nothing.

    python scripts/tenancy/scan_query_sites.py            # writes docs/tenancy/query_sites.csv and prints a summary

Finds, per non-test Python file under crm/ and engage/:
  * ORM sites     Model.objects.<method>(...), get_object_or_404(Model, ...), Model(...) construction
  * related sites  <obj>.<related_name>.<method>(...) / <obj>.<x>_set.<method>(...)   (APPROXIMATE: name-based)
  * raw SQL        .raw( .extra( cursor.execute(
Each site is classified read / write / delete / create / aggregate, tagged with the enclosing function, and with whether
the model is tenant-owned (needs organization scoping) or platform-global. Tenant ownership comes from TENANT_OWNED below;
it is the single list the Phase 2 migration plan is built on.
"""
import ast
import collections
import csv
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCAN_DIRS = ("crm", "engage")

# Platform-global models: not scoped by organization (identity and platform plumbing).
GLOBAL_MODELS = {"AccessControl", "AuthRequestLog", "AutomationLog"}
# django.contrib.auth models: identity is global; tenancy comes from OrganizationMembership (Phase 2).
AUTH_MODELS = {"User", "Group", "Permission"}

READ = {"get", "filter", "exclude", "all", "first", "last", "exists", "count", "values", "values_list", "order_by", "select_related",
        "prefetch_related", "iterator", "in_bulk", "latest", "earliest", "only", "defer", "distinct", "none", "union", "annotate",
        "select_for_update", "using", "alias", "reverse", "dates", "datetimes"}
AGG = {"aggregate"}
WRITE = {"update", "update_or_create", "bulk_update", "save", "get_or_create"}
CREATE = {"create", "bulk_create"}
DELETE = {"delete", "_raw_delete"}


def classify(method):
    if method in DELETE:
        return "delete"
    if method in CREATE:
        return "create"
    if method in WRITE:
        return "write"
    if method in AGG:
        return "aggregate"
    return "read"


def model_catalog():
    """({model: file}, {related_name: model}) from the models.py files."""
    models, related = {}, {}
    for d in SCAN_DIRS:
        path = ROOT / d / "models.py"
        if not path.exists():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and any("Model" in ast.unparse(b) for b in node.bases):
                models[node.name] = f"{d}/models.py"
                for b in node.body:
                    if isinstance(b, ast.Assign) and isinstance(b.value, ast.Call):
                        fn = getattr(b.value.func, "attr", getattr(b.value.func, "id", ""))
                        if fn in ("ForeignKey", "OneToOneField", "ManyToManyField"):
                            for kw in b.value.keywords:
                                if kw.arg == "related_name" and isinstance(kw.value, ast.Constant) and kw.value.value not in ("+", None):
                                    target = ast.unparse(b.value.args[0]).strip("'\"").split(".")[-1] if b.value.args else ""
                                    related.setdefault(kw.value.value, (node.name, target))
    return models, related


def chain_model(node, models):
    """Model name when `node` is a call chain rooted at Model.objects (e.g. Lead.objects.filter(...).update(...)), else None."""
    while isinstance(node, (ast.Call, ast.Attribute)):
        if isinstance(node, ast.Attribute) and node.attr == "objects" and isinstance(node.value, ast.Name):
            return node.value.id if (node.value.id in models or node.value.id in AUTH_MODELS or node.value.id in GLOBAL_MODELS) else None
        node = node.func if isinstance(node, ast.Call) else node.value
    return None


class Visitor(ast.NodeVisitor):
    def __init__(self, rel, models, related):
        self.rel, self.models, self.related = rel, models, related
        self.rows, self.stack = [], []

    def where(self):
        return ".".join(self.stack) or "<module>"

    def add(self, node, model, kind, method, form):
        owner = "global" if model in GLOBAL_MODELS else "auth-identity" if model in AUTH_MODELS else "tenant" if model in self.models else "unknown"
        self.rows.append((self.rel, node.lineno, self.where(), model, owner, kind, method, form))

    def visit_FunctionDef(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node):
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    def visit_Call(self, node):
        f = node.func
        # terminal mutators at the END of a chain: Model.objects.filter(...).update(...) / .delete()
        if isinstance(f, ast.Attribute) and f.attr in (WRITE | DELETE | {"bulk_update"}) and f.attr != "save":
            root = chain_model(f.value, self.models)
            if root and not (isinstance(f.value, ast.Attribute) and f.value.attr == "objects"):
                self.add(node, root, classify(f.attr), f.attr, "mutation")
        # Model.objects.<method>(...)
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Attribute) and f.value.attr == "objects" and isinstance(f.value.value, ast.Name):
            model = f.value.value.id
            if model in self.models or model in AUTH_MODELS or model in GLOBAL_MODELS:
                self.add(node, model, classify(f.attr), f.attr, "objects")
        # get_object_or_404(Model, ...) / get_list_or_404
        elif isinstance(f, ast.Name) and f.id in ("get_object_or_404", "get_list_or_404") and node.args:
            a = node.args[0]
            if isinstance(a, ast.Name) and (a.id in self.models or a.id in AUTH_MODELS):
                self.add(node, a.id, "read", f.id, "shortcut")
        # Model(...) construction
        elif isinstance(f, ast.Name) and f.id in self.models:
            self.add(node, f.id, "create", "construct", "constructor")
        # raw SQL
        elif isinstance(f, ast.Attribute) and f.attr in ("raw", "extra"):
            self.add(node, "?", "raw", f.attr, "raw-sql")
        elif isinstance(f, ast.Attribute) and f.attr in ("execute", "executemany") and "cursor" in ast.unparse(f.value):
            self.add(node, "?", "raw", f.attr, "raw-sql")
        # related manager: obj.<related_name>.<method>(...) or obj.<x>_set.<method>(...)
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Attribute):
            rel = f.value.attr
            if rel in self.related and f.attr in (READ | AGG | WRITE | CREATE | DELETE):
                self.add(node, self.related[rel][0], classify(f.attr), f.attr, "related~")
            elif rel.endswith("_set") and f.attr in (READ | AGG | WRITE | CREATE | DELETE):
                self.add(node, rel[:-4].title().replace("_", ""), classify(f.attr), f.attr, "related~")
        self.generic_visit(node)


def main():
    models, related = model_catalog()
    rows = []
    for d in SCAN_DIRS:
        for path in sorted((ROOT / d).rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            name = path.name
            if "/migrations/" in rel or name.startswith("tests") or name == "tests.py" or "/tests/" in rel:
                continue
            v = Visitor(rel, models, related)
            v.visit(ast.parse(path.read_text(encoding="utf-8")))
            rows += v.rows
    out = ROOT / "docs" / "tenancy" / "query_sites.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "line", "function", "model", "ownership", "kind", "method", "form"])
        w.writerows(rows)
    by = collections.Counter
    print(f"models found: {len(models)}   total sites: {len(rows)}   csv: {out.relative_to(ROOT)}")
    print("by ownership:", dict(by(r[4] for r in rows)))
    print("by kind     :", dict(by(r[5] for r in rows)))
    print("by form     :", dict(by(r[7] for r in rows)))
    print("raw SQL sites:", [(r[0], r[1]) for r in rows if r[5] == "raw"])
    return rows, models


if __name__ == "__main__":
    main()
