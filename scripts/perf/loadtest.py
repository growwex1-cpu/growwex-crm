#!/usr/bin/env python3
"""
Concurrent-user load test for a STAGING deployment (needs `requests`; not run in the build sandbox).

  GC_USER=loadtest GC_PASS=... python3 scripts/perf/loadtest.py --base https://staging.example.com \\
      --users 10 --duration 60 --i-am-not-testing-production

Each virtual user signs in (CSRF-aware), then loops over a realistic page mix with think time. Reports per path:
requests, errors, p50/p95/p99 latency, plus overall throughput. Safe by construction: GET only (after login), concurrency
capped at 50, refuses to start without the explicit flag so it is never pointed at production by accident.
Use a dedicated read-capable test account. Pair it with `manage.py perf_audit` (DB view) and ops_dashboard (server view).
"""
import argparse, os, random, re, statistics, sys, threading, time
from collections import defaultdict

import requests

PAGES = [("/", 30), ("/leads/all/?per_page=50", 25), ("/leads/all/?page=2&rows=1&per_page=50", 15), ("/contacts/", 10),
         ("/leads/mine/", 10), ("/leads/add/", 5), ("/dashboard/widget/recent_imports/", 5)]
lock = threading.Lock()
lat, errs, codes = defaultdict(list), defaultdict(int), defaultdict(lambda: defaultdict(int))


def login(base, user, pw):
    s = requests.Session()
    r = s.get(f"{base}/login/", timeout=20)
    m = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', r.text)
    if not m:
        raise SystemExit("login page has no CSRF token")
    r = s.post(f"{base}/login/", data={"username": user, "password": pw, "csrfmiddlewaretoken": m.group(1)},
               headers={"Referer": f"{base}/login/"}, timeout=20, allow_redirects=False)
    if r.status_code not in (302, 303):
        raise SystemExit(f"login failed ({r.status_code})")
    return s


def worker(base, user, pw, stop, think):
    s = login(base, user, pw)
    paths, weights = zip(*PAGES)
    while time.time() < stop:
        path = random.choices(paths, weights)[0]
        hdr = {"X-Requested-With": "fetch"} if ("rows=1" in path or "widget" in path) else {}
        t0 = time.perf_counter()
        try:
            r = s.get(base + path, headers=hdr, timeout=30)
            dt = (time.perf_counter() - t0) * 1000
            with lock:
                lat[path].append(dt); codes[path][r.status_code] += 1
                if r.status_code >= 500 or r.status_code == 429:
                    errs[path] += 1
        except requests.RequestException:
            with lock:
                errs[path] += 1; codes[path]["exc"] += 1
        time.sleep(random.uniform(*think))


def pct(v, p):
    v = sorted(v)
    return v[min(len(v) - 1, int(len(v) * p / 100))]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True); ap.add_argument("--users", type=int, default=10)
    ap.add_argument("--duration", type=int, default=60); ap.add_argument("--think", default="0.5,2.0")
    ap.add_argument("--i-am-not-testing-production", action="store_true")
    a = ap.parse_args()
    if not a.i_am_not_testing_production:
        sys.exit("Refusing to run: pass --i-am-not-testing-production (use a staging copy).")
    if a.users > 50:
        sys.exit("Capped at 50 virtual users.")
    user, pw = os.environ.get("GC_USER"), os.environ.get("GC_PASS")
    if not user or not pw:
        sys.exit("Set GC_USER and GC_PASS (a dedicated test account).")
    think = tuple(float(x) for x in a.think.split(","))
    stop = time.time() + a.duration
    ts = [threading.Thread(target=worker, args=(a.base.rstrip("/"), user, pw, stop, think), daemon=True) for _ in range(a.users)]
    t0 = time.time(); [t.start() for t in ts]; [t.join() for t in ts]
    total = sum(len(v) for v in lat.values())
    print(f"{a.users} users, {a.duration}s: {total} requests, {total / max(1, time.time() - t0):.1f} req/s")
    print(f"{'path':<44}{'n':>6}{'err':>5}{'p50':>8}{'p95':>8}{'p99':>8}  status")
    for path, v in sorted(lat.items()):
        print(f"{path:<44}{len(v):>6}{errs[path]:>5}{statistics.median(v):>8.0f}{pct(v, 95):>8.0f}{pct(v, 99):>8.0f}  {dict(codes[path])}")


if __name__ == "__main__":
    main()
