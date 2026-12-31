"""Django-free sanity checks (run from anywhere): python scripts/static_checks.py
Compiles every .py, checks template tag balance, that every {% url %} name exists in crm/urls.py, and that every
{% static %}/include/extends target exists. NOT a substitute for `manage.py test`."""
import glob, os, py_compile, re, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
fails = 0
def fail(msg):
    global fails; fails += 1; print("FAIL:", msg)

tmp = tempfile.mkdtemp()
for f in glob.glob(ROOT + "/**/*.py", recursive=True):
    if os.sep + "staticfiles" + os.sep in f: continue
    try: py_compile.compile(f, doraise=True, cfile=os.path.join(tmp, "x.pyc"))
    except Exception as e: fail(f"compile {f}: {e}")

names = set(re.findall(r'name="([^"]+)"', open(ROOT + "/crm/urls.py", encoding="utf-8").read()))
# engage/urls.py declares app_name = "engage": its routes are referenced in templates as engage:<name>
names |= {"engage:" + n for n in re.findall(r'name="([^"]+)"', open(ROOT + "/engage/urls.py", encoding="utf-8").read())}
pairs = [("if", "endif"), ("for", "endfor"), ("block", "endblock"), ("with", "endwith"), ("comment", "endcomment")]
for f in glob.glob(ROOT + "/templates/**/*.*", recursive=True):
    t = open(f, encoding="utf-8").read()
    for n in re.findall(r"\{%\s*url\s+['\"]([^'\"]+)['\"]", t):
        if n not in names and not n.startswith("admin"): fail(f"{f}: unknown url name {n}")
    for s in re.findall(r"\{%\s*static\s+'([^']+)'", t):
        if not os.path.exists(ROOT + "/static/" + s): fail(f"{f}: missing static {s}")
    for s in re.findall(r"\{%\s*(?:include|extends)\s+\"([^\"]+)\"", t):
        if not os.path.exists(ROOT + "/templates/" + s): fail(f"{f}: missing template {s}")
    if f.endswith(".html"):
        for o, c in pairs:
            a = len(re.findall(r"\{%\s*" + o + r"\b", t)); b = len(re.findall(r"\{%\s*" + c + r"\b", t))
            if a != b: fail(f"{f}: {o}/{c} {a}!={b}")
for f in glob.glob(ROOT + "/static/css/*.css"):
    s = open(f, encoding="utf-8").read()
    if s.count("{") != s.count("}"): fail(f"{f}: unbalanced braces")
print("static checks:", "PASS" if not fails else f"{fails} FAILURE(S)")
sys.exit(1 if fails else 0)
