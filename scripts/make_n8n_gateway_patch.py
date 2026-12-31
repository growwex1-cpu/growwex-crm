#!/usr/bin/env python3
"""
Build an IMPORT-READY copy of your 'WhatsApp Delivery Status' n8n workflow that works behind the Growwex gateway.
It never edits or contacts your live workflow: you import the produced file as a NEW, INACTIVE workflow and review it.

    python scripts/make_n8n_gateway_patch.py WhatsApp_Delivery_Status.json out.json [--staging] [--no-both-branches]

Changes (everything else, including all Code-node logic, is byte-for-byte the same):
 1. Adds a second trigger "Growwex Gateway Webhook (POST)" on path `whatsapp-gateway` with n8n Header Auth, wired into the
    SAME "Classify Request" node. The original `whatsapp-webhook` trigger (GET+POST) is left in place so Meta can be pointed
    back at it for rollback with no change.
 2. (default; --no-both-branches to skip) "Respond OK (200)" feeds BOTH "Extract Statuses" and "Process Incoming Message"
    and the "Has statuses[]?" IF node is removed, so a request containing both statuses and messages is fully processed.
    Each Code node already extracts only its own type, so single-type requests behave exactly as before.
 3. The hard-coded verify token is REPLACED by a placeholder (set a new one yourself; never commit it).
 --staging: suffixes both webhook paths with -staging and the name with [STAGING], so it can run next to the live workflow.
The output has no id/versionId/webhookId and active=false, so n8n imports it as a new workflow.
"""
import copy
import json
import re
import sys
import uuid

PLACEHOLDER = "REPLACE_WITH_A_NEW_VERIFY_TOKEN"
GATEWAY_NODE = "Growwex Gateway Webhook (POST)"


def patch(wf, staging=False, both_branches=True):
    wf = copy.deepcopy(wf)
    suffix = "-staging" if staging else ""
    for k in ("id", "versionId"):
        wf.pop(k, None)
    wf["active"], wf["pinData"], wf["tags"] = False, {}, []
    wf["meta"] = {}
    wf["name"] = wf["name"] + " (Growwex gateway)" + (" [STAGING]" if staging else "")
    nodes = {n["name"]: n for n in wf["nodes"]}

    cl = nodes["Classify Request"]["parameters"]
    cl["jsCode"], count = re.subn(r"(EXPECTED_VERIFY_TOKEN\s*=\s*)'[^']*'", r"\1'" + PLACEHOLDER + "'", cl["jsCode"])
    if count != 1:
        raise SystemExit("Could not find exactly one EXPECTED_VERIFY_TOKEN assignment; refusing to guess.")

    orig = nodes["Meta Webhook (GET + POST)"]
    orig.pop("webhookId", None)
    orig["parameters"]["path"] = orig["parameters"]["path"] + suffix
    x, y = orig.get("position", [0, 0])
    gw = {"parameters": {"httpMethod": "POST", "path": "whatsapp-gateway" + suffix, "authentication": "headerAuth",
                         "responseMode": "responseNode", "options": {}},
          "type": "n8n-nodes-base.webhook", "typeVersion": orig.get("typeVersion", 2.1), "position": [x, y - 220],
          "id": str(uuid.uuid4()), "name": GATEWAY_NODE,
          "credentials": {"httpHeaderAuth": {"name": "Growwex Gateway Token"}}}
    wf["nodes"].append(gw)
    wf["connections"][GATEWAY_NODE] = {"main": [[{"node": "Classify Request", "type": "main", "index": 0}]]}

    note = ["", "GROWWEX GATEWAY COPY: second trigger `whatsapp-gateway` (Header Auth) feeds the same Classify Request."]
    if both_branches:
        wf["nodes"] = [n for n in wf["nodes"] if n["name"] != "Has statuses[]?"]
        wf["connections"].pop("Has statuses[]?", None)
        wf["connections"]["Respond OK (200)"] = {"main": [[{"node": "Extract Statuses", "type": "main", "index": 0},
                                                           {"node": "Process Incoming Message", "type": "main", "index": 0}]]}
        note.append("Routing: Respond OK feeds BOTH extractors, so a request with statuses AND messages is fully processed.")
    sticky = nodes.get("Note - how this works")
    if sticky is not None:
        sticky["parameters"]["content"] = sticky["parameters"].get("content", "") + "\n".join(note)
    names = [n["name"] for n in wf["nodes"]]
    assert len(names) == len(set(names)), "duplicate node names"
    for src, outs in wf["connections"].items():
        assert src in names, src
        for branch in outs["main"]:
            for c in branch:
                assert c["node"] in names, c["node"]
    return wf


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 2:
        sys.exit(__doc__)
    wf = patch(json.load(open(args[0], encoding="utf-8")), "--staging" in sys.argv, "--no-both-branches" not in sys.argv)
    json.dump(wf, open(args[1], "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    print("written", args[1])


if __name__ == "__main__":
    main()
