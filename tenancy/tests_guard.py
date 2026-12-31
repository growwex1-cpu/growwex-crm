import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[1]


class GuardTests(SimpleTestCase):
    def test_no_unscoped_access_outside_the_allow_list(self):
        r = subprocess.run([sys.executable, str(ROOT / "scripts/tenancy/guard_forbidden_patterns.py")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_guard_catches_a_violation(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("g", ROOT / "scripts/tenancy/guard_forbidden_patterns.py")
        g = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(g)
        self.assertTrue(g.PATTERNS["all_orgs"].search("Lead.all_orgs.filter(pk=1)"))
        self.assertTrue(g.PATTERNS["raw_sql"].search("Lead.objects.raw('select 1')"))
        self.assertFalse(g.PATTERNS["all_orgs"].search("Lead.objects.filter(pk=1)"))
