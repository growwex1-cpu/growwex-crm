"""
Webhook payload -> normalised events. Pure and defensive: any malformed part is skipped, never raised.
Call only AFTER the signature has been verified.
"""
import datetime

OBJECT = "whatsapp_business_account"
STATUS_VALUES = {"sent", "delivered", "read", "failed"}


def _ts(value):
    try:
        return datetime.datetime.fromtimestamp(int(value), tz=datetime.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _s(value, limit):
    return value[:limit] if isinstance(value, str) else ""


def parse_payload(payload, phone_number_id=None):
    """-> list of event dicts.
    {"kind": "message", "wamid", "from", "timestamp", "type", "text"}
    {"kind": "status", "wamid", "status", "timestamp", "recipient", "error_code", "error_message"}
    Entries for a different phone_number_id (when given) are ignored. Unknown fields/types are ignored."""
    events = []
    if not isinstance(payload, dict) or payload.get("object") != OBJECT or not isinstance(payload.get("entry"), list):
        return events
    for entry in payload["entry"]:
        for change in (entry.get("changes") or []) if isinstance(entry, dict) else []:
            if not isinstance(change, dict) or change.get("field") != "messages":
                continue
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            meta = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
            if phone_number_id and str(meta.get("phone_number_id", "")) != str(phone_number_id):
                continue
            for m in value.get("messages") or []:
                if not isinstance(m, dict) or not m.get("id") or not m.get("from"):
                    continue
                mtype = _s(m.get("type"), 30) or "unknown"
                text = _s((m.get("text") or {}).get("body"), 4096) if mtype == "text" and isinstance(m.get("text"), dict) else ""
                events.append({"kind": "message", "wamid": _s(m["id"], 128), "from": _s(str(m["from"]), 20),
                               "timestamp": _ts(m.get("timestamp")), "type": mtype, "text": text})
            for st in value.get("statuses") or []:
                if not isinstance(st, dict) or not st.get("id") or st.get("status") not in STATUS_VALUES:
                    continue
                errs = st.get("errors") if isinstance(st.get("errors"), list) else []
                e0 = errs[0] if errs and isinstance(errs[0], dict) else {}
                events.append({"kind": "status", "wamid": _s(st["id"], 128), "status": st["status"],
                               "timestamp": _ts(st.get("timestamp")), "recipient": _s(str(st.get("recipient_id", "")), 20),
                               "error_code": _s(str(e0.get("code", "")), 20),
                               "error_message": _s(e0.get("title") or e0.get("message") or "", 300)})
    return events
