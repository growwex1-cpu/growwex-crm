"""
Staff-scoped caller identification and follow-up retrieval.

Same ownership rule as the call-sync (crm/calling_api._match_targets): only a Lead assigned_to THIS staff member or a Contact
current_assigned_to THIS staff member can match. reference_by never grants a match. A lead beats a contact; among several leads the
newest wins, among several contacts the highest id wins (deterministic), and the response says how many other records share
the number so the UI never silently shows one customer as if it were the only one.
"""
from crm import followups
from crm.models import Contact, Lead, PrivilegedNumber, normalize_phone, user_label

MIN_DIGITS = 6
MAX_CANDIDATES = 6


def contact_display_id(contact):
    return f"C-{contact.pk}"


def followup_block(obj):
    """The ACTIONABLE (pending, dated, non-terminal) follow-up of a lead/contact, else None. Completed ones are never returned."""
    if not followups.is_actionable(obj):
        return None
    return {
        "date": obj.next_followup_date.isoformat(),
        "time": obj.next_followup_time.strftime("%H:%M") if obj.next_followup_time else "",
        "purpose": (obj.followup_notes or "").strip()[:1000],
        "status": "pending",
    }


def _describe(kind, obj, owner, multiple):
    is_lead = kind == "lead"
    last = obj.last_contacted
    return {
        "match": kind, "id": obj.pk,
        "display_id": obj.display_id if is_lead else contact_display_id(obj),
        "name": obj.customer_name if is_lead else obj.name,
        "requirement": (obj.requirement or "")[:200],
        "assigned_staff": user_label(owner),
        "status": obj.status, "status_label": obj.get_status_display(),
        "interest_label": obj.get_interest_display() if is_lead and obj.interest else "",
        "last_followup_at": last.isoformat() if last else "",
        "followup": followup_block(obj),
        "multiple_matches": multiple,
    }


def find(staff, raw_phone):
    """
    (kind, obj, extra_matches) for this staff member's records, or ("invalid", None, 0) for an unusable number,
    or ("unknown", None, 0). Privileged (owner / excluded) numbers are reported as unknown: the CRM never reveals them.
    """
    norm = normalize_phone(raw_phone)
    if len(norm) < MIN_DIGITS:
        return "invalid", None, 0
    if norm in PrivilegedNumber.active_normalized_set():
        return "unknown", None, 0
    leads = list(Lead.objects.filter(assigned_to_id=staff.pk, phone_normalized=norm)
                 .select_related("assigned_to").order_by("-created_at", "-id")[:MAX_CANDIDATES])
    if leads:
        return "lead", leads[0], len(leads) - 1
    contacts = list(Contact.objects.filter(current_assigned_to_id=staff.pk, phone_normalized=norm, is_deleted=False)
                    .select_related("current_assigned_to").order_by("-id")[:MAX_CANDIDATES])
    if contacts:
        return "contact", contacts[0], len(contacts) - 1
    return "unknown", None, 0


def lookup(staff, raw_phone):
    kind, obj, extra = find(staff, raw_phone)
    if kind == "invalid":
        return None
    if obj is None:
        return {"match": "unknown", "followup": None, "multiple_matches": 0}
    owner = obj.assigned_to if kind == "lead" else obj.current_assigned_to
    return _describe(kind, obj, owner, extra)
