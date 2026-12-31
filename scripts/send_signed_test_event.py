#!/usr/bin/env python3
"""
Send ONE clearly synthetic, correctly signed WhatsApp webhook event to a Growwex gateway (for staging dry runs).

SAFETY: use it only against a Growwex instance whose WHATSAPP_N8N_FORWARD_URL points at a THROWAWAY receiver (a copy of
the workflow with sending disabled, a local listener, or a request-bin), never at the production n8n webhook: the event
is fake but the receiver cannot tell. The event is an inbound text from a non-existent number; nothing is sent to anyone.

    set WHATSAPP_APP_SECRET=...            (same App Secret saved in that Growwex)
    python scripts/send_signed_test_event.py https://staging.example.com/engage/webhook/whatsapp/ 111222333
(second argument = the Phone Number ID configured in Growwex)
"""
import hashlib
import hmac
import json
import os
import sys
import time
import uuid

import requests


def main():
    if len(sys.argv) != 3 or not os.environ.get("WHATSAPP_APP_SECRET"):
        sys.exit(__doc__)
    url, phone_id = sys.argv[1], sys.argv[2]
    wamid = "wamid.GROWWEX_SYNTHETIC_" + uuid.uuid4().hex[:16]
    payload = {"object": "whatsapp_business_account", "entry": [{"id": "0", "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"display_phone_number": "0", "phone_number_id": phone_id},
        "messages": [{"from": "10000000000", "id": wamid, "timestamp": str(int(time.time())), "type": "text",
                      "text": {"body": "SYNTHETIC TEST EVENT - ignore"}}]}}]}]}
    raw = json.dumps(payload, indent=2).encode()
    sig = "sha256=" + hmac.new(os.environ["WHATSAPP_APP_SECRET"].encode(), raw, hashlib.sha256).hexdigest()
    r = requests.post(url, data=raw, headers={"Content-Type": "application/json", "X-Hub-Signature-256": sig,
                                              "User-Agent": "growwex-synthetic-test"}, timeout=20, allow_redirects=False)
    print(r.status_code, r.text[:300])
    print("synthetic message id:", wamid)


if __name__ == "__main__":
    main()
