#!/usr/bin/env python3
"""
Static stand-in for `manage.py makemigrations --check` + import checks, for environments where Django cannot be installed.
It replays every migration from its AST and compares the resulting schema with the model definitions. It is NOT a replacement for
Django's own check (run that locally), but it catches the usual blind-coding mistakes:

  * a model field with no migration (or a migration field with no model field), wrong field class, wrong null/blank/unique/...,
  * constraint / index names that exist in models but not in migrations (and vice versa),
  * `from .x import y` / `from app.x import y` where module x or name y does not exist,
  * migration dependency problems (missing target, multiple leaf nodes, cross-app cycles),
  * names used but never defined (typos) in project modules.

    python scripts/static_django_check.py [--apps crm engage tenancy ...]    (exit 1 on any ERROR)
"""
import ast
import builtins
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
SKIP_DIRS = {"staticfiles", "node_modules", ".git", "venv", ".venv", ".venv-verify", "__pycache__"}
errors, warns = [], []
SIG = ("null", "blank", "unique", "max_length", "db_index", "default", "primary_key", "on_delete", "related_name", "to",
       "auto_now", "auto_now_add", "max_digits", "decimal_places", "through", "upload_to", "choices", "editable")
SOFT = {"choices", "editable"}   # compared, but reported as warnings (large literal formatting differences)


def err(msg):
    errors.append(msg)


def project_apps():
    return sorted(p.parent.name for p in ROOT.glob("*/models.py") if p.parent.name not in SKIP_DIRS)


def py_files():
    for p in ROOT.rglob("*.py"):
        if not (set(p.relative_to(ROOT).parts) & SKIP_DIRS):
            yield p


def norm_value(node, app=None, models_in_app=()):
    src = ast.unparse(node)
    for prefix in ("models.deletion.", "django.db.models.deletion.", "django.db.models.", "models."):
        if src.startswith(prefix):
            src = src[len(prefix):]
    return src.replace("'", '"')


def norm_to(node, app, models_in_app):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        v = node.value
        if "." in v:
            a, m = v.split(".", 1)
            return f"{a.lower()}.{m.lower()}"
        return f"{app}.{v.lower()}"
    src = ast.unparse(node)
    if src.endswith("AUTH_USER_MODEL"):
        return "AUTH_USER_MODEL"
    if isinstance(node, ast.Name) and node.id in models_in_app:
        return f"{app}.{node.id.lower()}"
    return src.lower()


def field_sig(call, app, models_in_app):
    """(class name, {kwarg: normalised value}) for a Field(...) call node."""
    cls = getattr(call.func, "attr", getattr(call.func, "id", "?"))
    kw = {}
    if cls in ("ForeignKey", "OneToOneField", "ManyToManyField"):
        target = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "to"), None)
        if target is not None:
            kw["to"] = norm_to(target, app, models_in_app)
    for k in call.keywords:
        if k.arg == "default":
            try:
                kw["default"] = repr(ast.literal_eval(k.value))
            except Exception:  # noqa: BLE001 - a constant / function reference: cannot be compared statically
                kw["default"] = "<expr>"
        elif k.arg == "through":
            kw["through"] = ast.unparse(k.value).strip("'\"").split(".")[-1].lower()
        elif k.arg in SIG and k.arg != "to":
            kw[k.arg] = norm_value(k.value)
        elif k.arg == "to":
            kw["to"] = norm_to(k.value, app, models_in_app)
    if "on_delete" in kw:
        kw["on_delete"] = kw["on_delete"].split(".")[-1]
    if kw.get("related_name") == '"+"':
        kw["related_name"] = '"+"'
    return cls, kw


def is_field_call(node):
    if not isinstance(node, ast.Call):
        return False
    name = getattr(node.func, "attr", getattr(node.func, "id", ""))
    return name.endswith("Field") or name in ("ForeignKey", "OneToOneField", "ManyToManyField")


def model_constraint_names(cls):
    names = set()
    for b in cls.body:
        if isinstance(b, ast.ClassDef) and b.name == "Meta":
            for m in b.body:
                if isinstance(m, ast.Assign) and any(getattr(t, "id", "") in ("constraints", "indexes") for t in m.targets):
                    for call in ast.walk(m.value):
                        if isinstance(call, ast.Call):
                            for k in call.keywords:
                                if k.arg == "name" and isinstance(k.value, ast.Constant):
                                    names.add(k.value.value)
    return names


def collect_models(app):
    """{model: {'fields': {name: (cls, kw)}, 'names': set, 'abstract': bool}} for app/models.py incl. abstract bases from tenancy.base."""
    path = ROOT / app / "models.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    extra = {}
    base_path = ROOT / "tenancy" / "base.py"
    if base_path.exists() and app != "tenancy":
        for n in ast.parse(base_path.read_text(encoding="utf-8")).body:
            if isinstance(n, ast.ClassDef):
                extra[n.name] = n
    out = {}

    def fields_of(cls, seen=()):
        fields = {}
        for base in cls.bases:
            bname = getattr(base, "id", getattr(base, "attr", ""))
            parent = classes.get(bname) or extra.get(bname)
            if parent is not None and bname not in seen:
                fields.update(fields_of(parent, seen + (bname,)))
        for b in cls.body:
            if isinstance(b, ast.Assign) and is_field_call(b.value) and isinstance(b.targets[0], ast.Name):
                fields[b.targets[0].id] = field_sig(b.value, app, set(classes))
        return fields

    def is_model(cls, seen=()):
        for base in cls.bases:
            txt = ast.unparse(base)
            if txt.endswith("Model"):
                return True
            bname = getattr(base, "id", getattr(base, "attr", ""))
            parent = classes.get(bname) or extra.get(bname)
            if parent is not None and bname not in seen and is_model(parent, seen + (bname,)):
                return True
        return False

    def abstract(cls):
        for b in cls.body:
            if isinstance(b, ast.ClassDef) and b.name == "Meta":
                for m in b.body:
                    if isinstance(m, ast.Assign) and any(getattr(t, "id", "") == "abstract" for t in m.targets):
                        return getattr(m.value, "value", False) is True
        return False

    def unmanaged(cls):
        for b in cls.body:
            if isinstance(b, ast.ClassDef) and b.name == "Meta":
                for m in b.body:
                    if isinstance(m, ast.Assign) and any(getattr(t, "id", "") == "managed" for t in m.targets):
                        return getattr(m.value, "value", True) is False
        return False

    for name, cls in classes.items():
        if is_model(cls) and not abstract(cls) and not unmanaged(cls):
            out[name.lower()] = {"fields": fields_of(cls), "names": model_constraint_names(cls)}
    return out


def migration_files(app):
    d = ROOT / app / "migrations"
    return sorted(p for p in d.glob("0*.py")) if d.exists() else []


def replay(app, models_in_app):
    state, cons = {}, {}
    for f in migration_files(app):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            op = node.func.attr
            kws = {k.arg: k.value for k in node.keywords}
            if op == "CreateModel":
                name = ast.literal_eval(kws["name"]).lower()
                state[name] = {}
                cons[name] = set()
                fl = kws.get("fields")
                for el in (fl.elts if fl is not None else []):
                    if isinstance(el, ast.Tuple) and len(el.elts) == 2 and is_field_call(el.elts[1]):
                        state[name][ast.literal_eval(el.elts[0])] = field_sig(el.elts[1], app, models_in_app)
                opts = kws.get("options")
                if opts is not None and isinstance(opts, ast.Dict):
                    for k, v in zip(opts.keys, opts.values):
                        if isinstance(k, ast.Constant) and k.value in ("constraints", "indexes"):
                            for call in ast.walk(v):
                                if isinstance(call, ast.Call):
                                    for kk in call.keywords:
                                        if kk.arg == "name" and isinstance(kk.value, ast.Constant):
                                            cons[name].add(kk.value.value)
            elif op in ("AddField", "AlterField") and "model_name" in kws:
                m = ast.literal_eval(kws["model_name"]).lower()
                if m in state and is_field_call(kws["field"]):
                    state[m][ast.literal_eval(kws["name"])] = field_sig(kws["field"], app, models_in_app)
            elif op == "RemoveField":
                m = ast.literal_eval(kws["model_name"]).lower()
                if m in state:
                    state[m].pop(ast.literal_eval(kws["name"]), None)
            elif op == "DeleteModel":
                state.pop(ast.literal_eval(kws["name"]).lower(), None)
            elif op in ("AddConstraint", "AddIndex"):
                m = ast.literal_eval(kws["model_name"]).lower()
                key = "constraint" if op == "AddConstraint" else "index"
                for call in ast.walk(kws[key]):
                    if isinstance(call, ast.Call):
                        for kk in call.keywords:
                            if kk.arg == "name" and isinstance(kk.value, ast.Constant):
                                cons.setdefault(m, set()).add(kk.value.value)
            elif op in ("RemoveConstraint", "RemoveIndex"):
                m = ast.literal_eval(kws["model_name"]).lower()
                nm = kws.get("name")
                if nm is not None:
                    cons.setdefault(m, set()).discard(ast.literal_eval(nm))
            elif op == "RenameField":
                m = ast.literal_eval(kws["model_name"]).lower()
                old, new = ast.literal_eval(kws["old_name"]), ast.literal_eval(kws["new_name"])
                if m in state and old in state[m]:
                    state[m][new] = state[m].pop(old)
    return state, cons


def check_schema(app):
    models = collect_models(app)
    state, cons = replay(app, {m for m in models})
    for m, info in models.items():
        if m not in state:
            err(f"[{app}] model {m} has no CreateModel in migrations")
            continue
        mig = state[m]
        for fname, (cls, kw) in info["fields"].items():
            if fname not in mig:
                err(f"[{app}.{m}] field '{fname}' is in the model but no migration adds it")
                continue
            mcls, mkw = mig[fname]
            if mcls != cls:
                err(f"[{app}.{m}.{fname}] field class differs: model {cls} vs migration {mcls}")
            for key in set(kw) | set(mkw):
                a, b = kw.get(key), mkw.get(key)
                if key == "default" and "<expr>" in (a, b):
                    continue
                if key == "max_length" and cls in ("EmailField", "URLField", "SlugField", "FileField") and (a is None or b is None):
                    continue
                if key in ("default", "choices", "editable", "db_index") and (a is None or b is None):
                    # defaults/db_index are omitted from deconstruction when they equal Django's own default
                    if key == "db_index" and (a in (None, "False") and b in (None, "False")):
                        continue
                    if a is None or b is None:
                        if key in SOFT:
                            continue
                if a != b:
                    msg = f"[{app}.{m}.{fname}] '{key}' differs: model={a} migration={b}"
                    (warns if key in SOFT else errors).append(msg)
        for fname in mig:
            if fname not in info["fields"] and fname != "id":
                err(f"[{app}.{m}] migrations still carry field '{fname}' that the model no longer has")
        declared, applied = info["names"], cons.get(m, set())
        for n in declared - applied:
            err(f"[{app}.{m}] constraint/index '{n}' is in the model but no migration creates it")
        for n in applied - declared:
            err(f"[{app}.{m}] constraint/index '{n}' exists in migrations but not in the model")
    for m in state:
        if m not in models:
            warns.append(f"[{app}] migrations create model {m} that models.py no longer defines (unmanaged/removed?)")


def check_dependencies(apps):
    nodes, deps = set(), {}
    for app in apps:
        for f in migration_files(app):
            node = (app, f.stem)
            nodes.add(node)
            tree = ast.parse(f.read_text(encoding="utf-8"))
            d = []
            for n in ast.walk(tree):
                if isinstance(n, ast.Assign) and any(getattr(t, "id", "") in ("dependencies",) for t in n.targets):
                    for el in n.value.elts:
                        if isinstance(el, ast.Tuple) and len(el.elts) == 2 and all(isinstance(x, ast.Constant) for x in el.elts):
                            d.append((el.elts[0].value, el.elts[1].value))
            deps[node] = d
    for node, ds in deps.items():
        for dep in ds:
            if dep[0] in apps and dep not in nodes:
                err(f"migration {node[0]}.{node[1]} depends on missing {dep[0]}.{dep[1]}")
    for app in apps:
        own = {n for n in nodes if n[0] == app}
        leaves = [n for n in own if not any(n in ds for ds in deps.values())]
        if len(leaves) > 1:
            err(f"app {app} has {len(leaves)} leaf migrations (needs a merge migration): {sorted(x[1] for x in leaves)}")
    # cycle detection
    state, stack = {}, []

    def visit(n):
        state[n] = 1
        for d in deps.get(n, []):
            if d in deps:
                if state.get(d) == 1:
                    err("migration dependency cycle: " + " -> ".join(f"{a}.{b}" for a, b in stack + [n, d]))
                elif d not in state:
                    stack.append(n)
                    visit(d)
                    stack.pop()
        state[n] = 2

    for n in list(deps):
        if n not in state:
            visit(n)


def module_exports(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = set()
    for n in tree.body:
        if isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)):
            names.add(n.name)
        elif isinstance(n, ast.Assign):
            for t in n.targets:
                for x in ast.walk(t):
                    if isinstance(x, ast.Name):
                        names.add(x.id)
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            names.add(n.target.id)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            for a in n.names:
                names.add((a.asname or a.name).split(".")[0])
        elif isinstance(n, (ast.If, ast.Try)):
            for x in ast.walk(n):
                if isinstance(x, (ast.FunctionDef, ast.ClassDef)):
                    names.add(x.name)
                elif isinstance(x, ast.Name) and isinstance(x.ctx, ast.Store):
                    names.add(x.id)
                elif isinstance(x, (ast.Import, ast.ImportFrom)):
                    for a in x.names:
                        names.add((a.asname or a.name).split(".")[0])
    return names


def resolve_module(app_pkg, level, module, current):
    """Path of the module an import refers to, or None when it is outside the project / a package without the file."""
    if level:
        base = current.parent
        for _ in range(level - 1):
            base = base.parent
        parts = module.split(".") if module else []
    else:
        base, parts = ROOT, module.split(".")
        if parts[0] not in {p.name for p in ROOT.iterdir() if p.is_dir()}:
            return "external"
    target = base.joinpath(*parts) if parts else base
    if (target.with_suffix(".py")).exists():
        return target.with_suffix(".py")
    if (target / "__init__.py").exists():
        return target / "__init__.py"
    return None


def check_imports():
    cache = {}
    for f in py_files():
        rel = f.relative_to(ROOT).as_posix()
        try:
            tree = ast.parse(f.read_text(encoding="utf-8"))
        except SyntaxError as e:
            err(f"SYNTAX {rel}: {e}")
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                if node.level == 0 and node.module and node.module.split(".")[0] in ("django", "requests", "cryptography", "openpyxl", "whitenoise"):
                    continue
                target = resolve_module(None, node.level, node.module or "", f)
                if target == "external":
                    continue
                if target is None:
                    # `from . import x` / `from pkg import submodule`: check names as submodules
                    err(f"{rel}:{node.lineno} imports from missing module {'.' * node.level}{node.module or ''}")
                    continue
                for a in node.names:
                    if a.name == "*":
                        continue
                    sub = target.parent / a.name if target.name == "__init__.py" else None
                    if sub is not None and ((sub.with_suffix(".py")).exists() or (sub / "__init__.py").exists()):
                        continue
                    if target not in cache:
                        cache[target] = module_exports(target)
                    if a.name not in cache[target]:
                        err(f"{rel}:{node.lineno} cannot import name '{a.name}' from {target.relative_to(ROOT).as_posix()}")


def check_undefined():
    for f in py_files():
        rel = f.relative_to(ROOT).as_posix()
        if "/migrations/" in rel:
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        defined = set(dir(builtins)) | {"__file__", "__name__"}
        for n in ast.walk(tree):
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for a in n.names:
                    defined.add((a.asname or a.name).split(".")[0])
            elif isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)):
                defined.add(n.name)
                if not isinstance(n, ast.ClassDef):
                    for a in n.args.args + n.args.kwonlyargs + n.args.posonlyargs:
                        defined.add(a.arg)
                    if n.args.vararg:
                        defined.add(n.args.vararg.arg)
                    if n.args.kwarg:
                        defined.add(n.args.kwarg.arg)
            elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
                defined.add(n.id)
            elif isinstance(n, ast.arg):
                defined.add(n.arg)
            elif isinstance(n, ast.ExceptHandler) and n.name:
                defined.add(n.name)
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in defined:
                err(f"{rel}:{n.lineno} name '{n.id}' is used but never defined/imported")


def main():
    apps = project_apps()
    if "--apps" in sys.argv:
        apps = sys.argv[sys.argv.index("--apps") + 1:]
    for app in apps:
        if (ROOT / app / "migrations").exists():
            check_schema(app)
    check_dependencies(set(project_apps()))
    check_imports()
    check_undefined()
    for w in warns:
        print("WARN :", w)
    for e in errors:
        print("ERROR:", e)
    print(f"static django check: {len(errors)} error(s), {len(warns)} warning(s); apps checked: {', '.join(apps)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
