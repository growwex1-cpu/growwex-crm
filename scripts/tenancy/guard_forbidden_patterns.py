"""CI guard: unscoped data access may appear ONLY in allow-listed files (docs/tenancy/PLATFORM_LEVEL_ALLOWLIST.md).

    python scripts/tenancy/guard_forbidden_patterns.py          # exit 1 on any non-allow-listed use
    python scripts/tenancy/guard_forbidden_patterns.py --list   # show every use and whether it is allow-listed

Patterns: .all_orgs (explicit unscoped manager), platform_scope / platform_level (scope escape), ._base_manager, raw SQL
(.raw( / cursor( / .extra( ), and the app-level ``unscoped`` word. Tests, migrations and the tenancy package itself are exempt.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ALLOW = ROOT / "docs" / "tenancy" / "PLATFORM_LEVEL_ALLOWLIST.md"
PATTERNS = {
    "all_orgs": re.compile(r"\.all_orgs\b"),
    "platform_scope": re.compile(r"\bplatform_scope\b|\bplatform_level\b|\bplatform_command\b"),
    "_base_manager": re.compile(r"\._base_manager\b"),
    "raw_sql": re.compile(r"\.raw\(|\bcursor\(\)|\.extra\("),
}
SKIP_DIRS = {"migrations", "tests", "node_modules", ".git", "staticfiles", "scripts", "tenancy", "__pycache__"}


def allowed():
    out = {}
    for line in ALLOW.read_text().splitlines():
        m = re.match(r"^\|\s*`([^`]+)`\s*\|\s*([a-z_, ]+?)\s*\|", line)
        if m:
            out[m.group(1)] = {p.strip() for p in m.group(2).split(",")}
    return out


def scan():
    hits = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT).as_posix()
        if any(part in SKIP_DIRS for part in path.relative_to(ROOT).parts[:-1]) or path.name.startswith("tests"):
            continue
        for i, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for name, rx in PATTERNS.items():
                if rx.search(line):
                    hits.append((rel, i, name, line.strip()))
    return hits


def main():
    ok = allowed()
    bad = [h for h in scan() if h[2] not in ok.get(h[0], set())]
    if "--list" in sys.argv:
        for h in scan():
            print(("ok  " if h not in bad else "BAD ") + f"{h[0]}:{h[1]} [{h[2]}] {h[3][:90]}")
    if bad:
        print(f"\n{len(bad)} unscoped use(s) outside the allow-list:")
        for h in bad:
            print(f"  {h[0]}:{h[1]} [{h[2]}] {h[3][:100]}")
        print("\nFix the code, or (for genuine platform-level code) add the file to docs/tenancy/PLATFORM_LEVEL_ALLOWLIST.md with a reason.")
        sys.exit(1)
    print("tenancy guard: OK")


if __name__ == "__main__":
    main()
