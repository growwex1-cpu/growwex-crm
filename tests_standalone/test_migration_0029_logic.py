"""
Executes the REAL forwards() of crm/migrations/0029_seed_requirements_backfill.py against a tiny in-memory stand-in for the
Django ORM (Django is not importable in some build sandboxes). It proves the migration's LOGIC; it does not prove Django
accepts the migration against a real database - that needs `manage.py migrate` on a copy of production (see report).
"""
import importlib.util, os, sys, types, unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, ROOT)

# --- stub only what the migration module imports at top level
dj = types.ModuleType("django"); db = types.ModuleType("django.db"); mg = types.ModuleType("django.db.migrations")
class _Migration: pass
mg.Migration = _Migration
mg.RunPython = type("RunPython", (), {"noop": staticmethod(lambda *a, **k: None), "__init__": lambda self, *a, **k: None})
db.migrations = mg; dj.db = db
sys.modules.update({"django": dj, "django.db": db, "django.db.migrations": mg})
spec = importlib.util.spec_from_file_location("m0029", os.path.join(ROOT, "crm/migrations/0029_seed_requirements_backfill.py"))
m0029 = importlib.util.module_from_spec(spec); spec.loader.exec_module(m0029)


class Row:
    _ids = 0
    def __init__(self, **kw):
        Row._ids += 1; self.pk = Row._ids; self.__dict__.update(kw)
    @property
    def category(self): return self._category
    def __getattr__(self, name):
        if name.endswith("_id"): return getattr(self, name[:-3]).pk
        raise AttributeError(name)


class QS(list):
    """Minimal queryset: only the calls the migration makes."""
    def select_related(self, *a): return self
    def distinct(self): return QS(dict.fromkeys(self))
    def values_list(self, field, flat=False): return QS(getattr(r, field) for r in self)
    def exclude(self, **kw): return QS(r for r in self if not all(getattr(r, k) == v for k, v in kw.items()))
    def update(self, **kw):
        for r in self: r.__dict__.update(kw)
        return len(self)


class Manager:
    def __init__(self, store, name): self.store, self.name = store, name
    def _match(self, r, kw):
        for k, v in kw.items():
            if k.endswith("__isnull"): 
                if (getattr(r, k[:-8]) is None) != v: return False
            elif getattr(r, k) != v: return False
        return True
    def all(self): return QS(self.store)
    def select_related(self, *a): return QS(self.store)
    def filter(self, **kw): return QS(r for r in self.store if self._match(r, kw))
    def exclude(self, **kw): return QS(self.store).exclude(**kw)
    def get_or_create(self, defaults=None, **kw):
        found = [r for r in self.store if all(getattr(r, k, None) == v for k, v in kw.items())]
        if found: return found[0], False
        row = Row(**kw, **(defaults or {}))
        if "category" in kw: row._category = kw["category"]
        row.requirement_ref = row.__dict__.get("requirement_ref"); self.store.append(row); return row, True


class Model:
    def __init__(self, store, name): self.objects = Manager(store, name)


class FakeApps:
    def __init__(self):
        self.stores = {n: [] for n in ("RequirementCategory", "Requirement", "RequirementField", "Lead", "StaffProfile")}
    def get_model(self, app, name): return Model(self.stores[name], name)


def lead(apps, text):
    r = Row(requirement=text, requirement_ref=None, requirement_category=None)
    apps.stores["Lead"].append(r); return r


class Forwards(unittest.TestCase):
    def run_migration(self, apps):
        m0029.forwards(apps, None)

    def test_seeds_catalogue_and_is_idempotent(self):
        apps = FakeApps(); self.run_migration(apps)
        counts = {k: len(v) for k, v in apps.stores.items()}
        self.assertEqual((counts["RequirementCategory"], counts["Requirement"], counts["RequirementField"]), (6, 44, 50))
        self.run_migration(apps)
        self.assertEqual({k: len(v) for k, v in apps.stores.items()}, counts, "second run adds nothing")

    def test_admin_edits_survive_a_rerun(self):
        apps = FakeApps(); self.run_migration(apps)
        home = next(r for r in apps.stores["Requirement"] if r.name == "Home Loan")
        home.aliases, home.is_active = "custom", False
        self.run_migration(apps)
        self.assertEqual((home.aliases, home.is_active), ("custom", False))

    def test_existing_leads_link_only_on_exact_name_or_unique_alias_and_text_is_never_changed(self):
        apps = FakeApps(); self.run_migration(apps)
        exact, spaced, hindi = lead(apps, "Home loan"), lead(apps, "  PERSONAL   LOAN "), lead(apps, "\u0939\u094b\u092e \u0932\u094b\u0928")
        alias, ambiguous, free, empty = lead(apps, "mediclaim"), lead(apps, "pension"), lead(apps, "Some old text"), lead(apps, "")
        partial = lead(apps, "Home")
        before = {r.pk: r.requirement for r in apps.stores["Lead"]}
        self.run_migration(apps)
        name = lambda r: r.requirement_ref.name if r.requirement_ref else None  # noqa: E731
        self.assertEqual(name(exact), "Home Loan"); self.assertEqual(name(spaced), "Personal Loan"); self.assertEqual(name(hindi), "Home Loan")
        self.assertEqual(name(alias), "Health Insurance")
        self.assertEqual(exact.requirement_category.key, "loans"); self.assertEqual(alias.requirement_category.key, "insurance")
        for r in (ambiguous, free, empty, partial):
            self.assertIsNone(r.requirement_ref, repr(r.requirement))
            self.assertIsNone(r.requirement_category)
        self.assertEqual({r.pk: r.requirement for r in apps.stores["Lead"]}, before, "requirement text untouched")

    def test_does_not_touch_staff_or_verify_any_email(self):
        apps = FakeApps()
        staff = Row(email_verified=False, email_verified_at=None); apps.stores["StaffProfile"].append(staff)
        self.run_migration(apps)
        self.assertFalse(staff.email_verified); self.assertIsNone(staff.email_verified_at)
        src = open(os.path.join(ROOT, "crm/migrations/0029_seed_requirements_backfill.py")).read()
        code_only = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotIn("StaffProfile", code_only); self.assertNotIn("email_verified", code_only)

    def test_already_linked_leads_are_left_alone(self):
        apps = FakeApps(); self.run_migration(apps)
        other = next(r for r in apps.stores["Requirement"] if r.name == "Life Insurance")
        l = lead(apps, "Home Loan"); l.requirement_ref, l.requirement_category = other, other.category
        self.run_migration(apps)
        self.assertEqual(l.requirement_ref.name, "Life Insurance")


if __name__ == "__main__":
    unittest.main()
