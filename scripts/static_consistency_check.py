#!/usr/bin/env python3
"""
Django-free consistency checks (stand-in for `manage.py check` + `makemigrations --check` where Django cannot be run):
  1. every {% url 'name' %} in every template is defined in a urls.py
  2. every view referenced in crm/urls.py exists in its module
  3. every {% static '...' %} file exists
  4. migrations form ONE linear chain
  5. new/changed model fields in models.py are present in migration 0028 (names + the Lead/StaffProfile additions)
  6. migration 0030 permission list == crm/permissions.py catalogue
Exit code 1 on any problem.
"""
import ast, glob, os, re, sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
os.chdir(ROOT)
problems = []

# ---- 1 + 2 url names / views
urls_src = open("crm/urls.py").read() + open("kota_money/urls.py").read()
names = set(re.findall(r'name="([^"]+)"', urls_src)) | {"login", "logout", "password_change", "password_change_done"}
tree = ast.parse(open("crm/urls.py").read())
imported = set()
for node in ast.walk(tree):
    if isinstance(node, ast.ImportFrom) and node.module is None:
        imported |= {a.name for a in node.names}
for mod, func in re.findall(r"\b(views[a-z_]*|api[a-z_]*|calling_api|staff_activity_api|views_[a-z_]+)\.([A-Za-z_]+)\b", open("crm/urls.py").read()):
    if func == "py":
        continue
    if mod not in imported:
        problems.append(f"urls.py uses module '{mod}' that is not imported")
        continue
    src = open(f"crm/{mod}.py").read()
    if not re.search(rf"^(def|class) {func}\b|^{func}\s*=", src, re.M):
        problems.append(f"urls.py references {mod}.{func} which does not exist")
for path in glob.glob("templates/**/*.html", recursive=True):
    txt = open(path, encoding="utf-8").read()
    for n in re.findall(r"{%\s*url\s+['\"]([^'\"]+)['\"]", txt):
        if n not in names and ":" not in n:        # "engage:..." etc. live in another app's urls.py
            problems.append(f"{path}: unknown url name '{n}'")
    for s in re.findall(r"{%\s*static\s+['\"]([^'\"]+)['\"]", txt):
        if not os.path.exists(os.path.join("static", s)):
            problems.append(f"{path}: static file missing: {s}")
for path in glob.glob("crm/*.py"):
    for n in re.findall(r"(?:redirect|reverse)\(\s*['\"]([a-z_]+)['\"]", open(path).read()):
        if n not in names and "/tests_" not in path:
            problems.append(f"{path}: redirect/reverse to unknown url name '{n}'")

# ---- 4 migration chain
mig = {}
for p in sorted(glob.glob("crm/migrations/0*.py")):
    src = open(p).read()
    deps = re.findall(r"\(\s*['\"]crm['\"],\s*['\"](\d{4}_[^'\"]+)['\"]\s*\)", src)
    mig[os.path.basename(p)[:-3]] = deps
leaves = [m for m in mig if not any(m in d for d in mig.values())]
if len(leaves) != 1:
    problems.append(f"migration graph has {len(leaves)} leaves: {leaves}")
for m, deps in mig.items():
    for d in deps:
        if d not in mig:
            problems.append(f"{m} depends on missing {d}")
nums = [int(m[:4]) for m in mig]
if nums != list(range(1, len(nums) + 1)):
    problems.append("migration numbers are not contiguous")

# ---- 5 model vs migration 0028
models_tree = ast.parse(open("crm/models.py").read())
def fields_of(cls):
    out = set()
    for n in cls.body:
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and isinstance(n.value, ast.Call):
            f = n.value.func
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "models" and f.attr.endswith(("Field", "Key", "OneToOneField")):
                out.add(n.targets[0].id)
    return out
classes = {n.name: n for n in models_tree.body if isinstance(n, ast.ClassDef)}
m28 = open("crm/migrations/0028_requirements_and_auth_tokens.py").read()
for model in ("RequirementCategory", "Requirement", "RequirementField", "AuthToken", "AuthRequestLog", "AutomationLog"):
    block = m28[m28.index(f"name='{model}'"):]
    block = block[: block.index("migrations.", 30)] if "migrations." in block[30:] else block
    for f in fields_of(classes[model]):
        if f != "id" and f"'{f}'" not in block:
            problems.append(f"model {model}.{f} missing from migration 0028")
for f in ("requirement_category", "requirement_ref", "extra_data", "sheet_tab", "create_token"):
    if f not in fields_of(classes["Lead"]):
        problems.append(f"Lead.{f} not in models.py")
    if f"name='{f}'" not in m28:
        problems.append(f"Lead.{f} not in migration 0028")
for f in ("email_verified", "email_verified_at"):
    if f"name='{f}'" not in m28 or f not in fields_of(classes["StaffProfile"]):
        problems.append(f"StaffProfile.{f} mismatch")

# ---- 6 permission list
import importlib.util
spec = importlib.util.spec_from_file_location("perm", "crm/permissions.py"); perm = importlib.util.module_from_spec(spec); spec.loader.exec_module(perm)
m30 = open("crm/migrations/0030_requirements_credentials_permissions.py").read()
in_mig = [t for t in re.findall(r"\('([a-z_]+)', '([^']*)'\)", m30) if t[0] != "crm"]
if in_mig != [tuple(t) for t in perm.PERMISSION_TUPLES]:
    problems.append("migration 0030 permission list differs from crm/permissions.py")

# ---- 7 every named route is classified in crm/ops/workload.py (offline copy of tests_hardening_autonomy's tripwire)
wl = ast.parse(open("crm/ops/workload.py").read())
classified = set()
for n in ast.walk(wl):
    if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in ("CRITICAL_ROUTES", "HEAVY_ROUTES", "BACKGROUND_ROUTES", "INTERACTIVE_ROUTES"):
        classified |= {c.value for c in ast.walk(n.value) if isinstance(c, ast.Constant) and isinstance(c.value, str)}
unclassified = sorted(names - classified - {"login", "logout", "password_change", "password_change_done"})
if unclassified:
    problems.append("routes not classified in crm/ops/workload.py: " + ", ".join(unclassified))
sets = {}
for n in ast.walk(wl):
    if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and n.targets[0].id in ("CRITICAL_ROUTES", "HEAVY_ROUTES", "BACKGROUND_ROUTES", "INTERACTIVE_ROUTES"):
        sets[n.targets[0].id] = {c.value for c in ast.walk(n.value) if isinstance(c, ast.Constant) and isinstance(c.value, str)}
keys = list(sets)
for i, a in enumerate(keys):
    for b in keys[i + 1:]:
        if sets[a] & sets[b]:
            problems.append(f"route classes overlap: {a} & {b}: {sorted(sets[a] & sets[b])}")

print("static consistency:", "OK" if not problems else f"{len(problems)} problem(s)")
for p in problems:
    print("  -", p)
sys.exit(1 if problems else 0)
