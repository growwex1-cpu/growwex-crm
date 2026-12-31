#!/usr/bin/env python3
"""
Contract test between the CRM's signed auth e-mail request and the n8n "Auth E-mail" workflow's own validation code.

It extracts `canonical_string` (crm/auth_tokens.py) and `sign_body` (crm/security_tokens.py) from the real source, builds the
request exactly as `build_signed_request` does, and feeds it to the REAL JavaScript of the workflow's "Validate & Build E-mail" node
(n8n_workflows/growwex_auth_email.json) under Node.  No Django, no network, no n8n instance needed.

    python scripts/test_auth_email_contract.py      (exit 1 on any mismatch)
"""
import ast
import hashlib
import hmac
import json
import pathlib
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / "n8n_workflows" / "growwex_auth_email.json"
PREFIX, SECRET = "https://crm.example.com", "shared-signing-secret-for-test"


def function_source(path, name):
    src = (ROOT / path).read_text(encoding="utf-8")
    node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == name)
    return ast.get_source_segment(src, node)


def load_signing():
    ns = {"hmac": hmac, "hashlib": hashlib}
    exec(function_source("crm/security_tokens.py", "sign_body"), ns)
    exec(function_source("crm/auth_tokens.py", "canonical_string"), ns)
    return ns["sign_body"], ns["canonical_string"]


def build_request(event, payload, key="the-header-key", secret=SECRET, ts=None):
    """Mirrors crm.auth_tokens.build_signed_request."""
    sign_body, canonical_string = load_signing()
    ts = int(ts or time.time())
    body = json.dumps({"event": event, **payload}, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-Growwex-Timestamp": str(ts)}
    if key:
        headers["X-Growwex-Key"] = key
    if secret:
        headers["X-Growwex-Signature"] = sign_body(secret, ts, canonical_string(event, payload))
    return body, headers


def workflow_code():
    wf = json.loads(WORKFLOW.read_text(encoding="utf-8"))
    return next(n for n in wf["nodes"] if n["name"] == "Validate & Build E-mail")["parameters"]["jsCode"]


NODE = r"""
const fs = require('fs');
const cases = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = {};
for (const c of cases) {
  let code = c.code;
  const state = {};
  const fn = new Function('$input', '$getWorkflowStaticData', 'require', code);
  const input = { first: () => ({ json: { headers: c.headers, body: c.body } }) };
  try {
    const res = fn(input, () => state, require);
    out[c.name] = res[0].json;
  } catch (e) { out[c.name] = { threw: String(e.message || e) }; }
}
console.log(JSON.stringify(out));
"""


def run(cases):
    with tempfile.TemporaryDirectory() as d:
        (pathlib.Path(d) / "run.js").write_text(NODE)
        (pathlib.Path(d) / "cases.json").write_text(json.dumps(cases))
        proc = subprocess.run(["node", str(pathlib.Path(d) / "run.js"), str(pathlib.Path(d) / "cases.json")], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        raise SystemExit("node failed: " + proc.stderr[:400])
    return json.loads(proc.stdout)


def main():
    configured = workflow_code().replace("https://CHANGE-ME.example.com", PREFIX).replace("const SIGNING_SECRET = 'CHANGE-ME';", f"const SIGNING_SECRET = '{SECRET}';")
    payload = {"to_email": "person@example.com", "name": "Test Person", "link": PREFIX + "/password-reset/abc123/", "expires_minutes": 30,
               "request_id": "auth-77", "initiated_by_admin": False}

    def case(name, event, p=None, code=None, **kw):
        body, headers = build_request(event, p or payload, **kw)
        return {"name": name, "code": code or configured, "headers": {k.lower(): v for k, v in headers.items()}, "body": json.loads(body)}

    stale = int(time.time()) - 3600
    cases = [
        case("reset_ok", "password_reset"),
        case("verify_ok", "verify_email"),
        case("changed_ok", "password_changed"),
        case("wrong_secret", "password_reset", secret="a-different-secret"),
        case("no_signature_sent", "password_reset", secret=""),
        case("stale_timestamp", "password_reset", ts=stale),
        case("foreign_link", "password_reset", p={**payload, "link": "https://evil.example.net/x"}),
        case("test_event_without_guard", "webhook_test", p={"event": "webhook_test", "test": True, "request_id": "t"}),
        case("unconfigured_workflow_as_exported", "password_reset", code=workflow_code()),
    ]
    got = run(cases)
    expect = {
        "reset_ok": lambda r: r.get("valid") is True and r.get("duplicate") is False and r.get("to_email") == "person@example.com",
        "verify_ok": lambda r: r.get("valid") is True,
        "changed_ok": lambda r: r.get("valid") is True,
        "wrong_secret": lambda r: r.get("valid") is False and r.get("error") == "bad signature",
        "no_signature_sent": lambda r: r.get("valid") is False and r.get("error") == "bad signature",
        "stale_timestamp": lambda r: r.get("valid") is False and "timestamp" in r.get("error", ""),
        "foreign_link": lambda r: r.get("valid") is False and r.get("error") == "link not allowed",
        "test_event_without_guard": lambda r: r.get("valid") is False and r.get("error") == "unknown event",
        "unconfigured_workflow_as_exported": lambda r: r.get("valid") is False and r.get("error") == "workflow not configured",
    }
    failed = 0
    for name, check in expect.items():
        ok = check(got[name])
        failed += 0 if ok else 1
        print(("PASS " if ok else "FAIL ") + name + "  ->  " + json.dumps({k: v for k, v in got[name].items() if k in ("valid", "error", "duplicate")}))
    print(f"auth e-mail contract: {len(expect) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
