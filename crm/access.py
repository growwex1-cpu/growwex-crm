"""
ONE place where "who may see / change what" is decided.

Every view, export, bulk action and AJAX endpoint must start from
visible_leads(user) / visible_contacts(user) — never from Lead.objects /
Contact.objects — so filters, search, pagination and manipulated query
strings can only ever narrow an already-authorized set.
"""
from django.db.models import Q
from django.http import Http404

from .settings_store import get_bool


def is_admin(user):
    """Admin level: the original admin flag, or a Django superuser (Super Admin). Holds every permission."""
    profile = getattr(user, "staff_profile", None)
    return bool(user.is_authenticated and ((profile and profile.is_admin) or user.is_superuser))


def is_super_admin(user):
    return bool(user.is_authenticated and user.is_active and user.is_superuser)


def has_perm(user, code):
    """One CRM permission by codename, e.g. has_perm(user, "leads_export"). Goes through Django's has_perm()."""
    return bool(user.is_authenticated and user.has_perm(f"crm.{code}"))


def has_any_perm(user, *codes):
    return any(has_perm(user, c) for c in codes)


def _legacy_switch(user, key):
    """
    The Settings switches 'staff can transfer / export' pre-date roles. They keep working for the role the old
    'staff' account maps to (Sales Executive) and for nobody else, so a custom role never gains a power from them.
    """
    from . import rbac

    return get_bool(key) and rbac.role_key(user) == "sales_executive"


def visible_leads(user):
    from .models import Lead

    qs = Lead.objects.all()
    if is_admin(user) or has_perm(user, "leads_view_all"):
        return qs
    if not has_perm(user, "leads_view"):
        return qs.none()
    cond = Q(assigned_to=user)
    if get_bool("referrer_keeps_access"):
        cond |= Q(reference_by=user)
    return qs.filter(cond)


def visible_contacts(user):
    from .models import Contact

    # Soft-deleted contacts (currently only ever produced by "Undo Import")
    # never show up anywhere a normal user or admin looks — lists, search,
    # exports, segments, counts, bulk actions. Restoring the import is the
    # only way back.
    qs = Contact.objects.filter(is_deleted=False)
    if is_admin(user) or has_perm(user, "contacts_view_all"):
        return qs
    if not has_perm(user, "contacts_view"):
        return qs.none()
    cond = Q(current_assigned_to=user)
    if get_bool("referrer_keeps_access"):
        cond |= Q(reference_by=user)
    return qs.filter(cond)


def get_visible_lead_or_404(user, pk):
    """Not-visible leads look exactly like non-existent ones (404, no info leak)."""
    try:
        return visible_leads(user).select_related("reference_by", "assigned_to", "original_assigned_to").get(pk=pk)
    except Exception:
        raise Http404("Lead not found")


def get_visible_contact_or_404(user, pk):
    try:
        return visible_contacts(user).select_related(
            "reference_by", "current_assigned_to", "import_batch"
        ).get(pk=pk)
    except Exception:
        raise Http404("Contact not found")


def can_edit_all(user, kind):
    """May edit / bulk-act on records owned by OTHER staff. kind = "lead" | "contact"."""
    return is_admin(user) or has_perm(user, f"{kind}s_edit_all")


def can_edit_lead(user, lead):
    if is_admin(user) or has_perm(user, "leads_edit_all"):
        return True
    if not has_perm(user, "leads_edit"):
        return False
    # The current owner edits. An unassigned lead can still be edited by its referrer.
    if lead.assigned_to_id == user.id:
        return True
    return lead.assigned_to_id is None and lead.reference_by_id == user.id


def can_edit_contact(user, contact):
    if is_admin(user) or has_perm(user, "contacts_edit_all"):
        return True
    if not has_perm(user, "contacts_edit"):
        return False
    if contact.current_assigned_to_id == user.id:
        return True
    return contact.current_assigned_to_id is None and contact.reference_by_id == user.id


def can_delete_lead(user, lead):
    if is_admin(user) or has_perm(user, "leads_delete_all"):
        return True
    return has_perm(user, "leads_delete") and lead.reference_by_id == user.id and lead.assigned_to_id in (None, user.id)


def can_delete_contact(user, contact):
    if is_admin(user) or has_perm(user, "contacts_delete_all"):
        return True
    return (has_perm(user, "contacts_delete") and contact.reference_by_id == user.id
            and contact.current_assigned_to_id in (None, user.id))


def can_transfer_lead(user, lead):
    if is_admin(user):
        return True
    if not (has_perm(user, "leads_assign") or _legacy_switch(user, "staff_can_transfer")):
        return False
    return can_edit_lead(user, lead)


def can_assign(user, kind):
    """May use the bulk assign / transfer tools for this kind of record."""
    return is_admin(user) or has_perm(user, f"{kind}s_assign") or (kind == "lead" and _legacy_switch(user, "staff_can_transfer"))


def can_assign_others(user, kind):
    """May hand a record to ANY staff member (the full Assign control), not just transfer one they own."""
    return is_admin(user) or (has_perm(user, f"{kind}s_assign") and has_perm(user, f"{kind}s_edit_all"))


def can_export(user, kind=None):
    """kind = "lead" | "contact" | None (either)."""
    if is_admin(user):
        return True
    codes = {"lead": ["leads_export"], "contact": ["contacts_export"]}.get(kind, ["leads_export", "contacts_export"])
    return has_any_perm(user, *codes) or _legacy_switch(user, "staff_can_export")


def can_bulk(user, action, kind):
    """
    May ``user`` run this bulk action on leads/contacts (kind)? Checked when the action is requested AND again when
    the background job runs, so a permission revoked in between stops it.
    Note scope is separate: without *_edit_all (see jobs.owned_only) only records the user owns are ever touched.
    """
    if is_admin(user):
        return True
    if action in ("status", "followup"):
        return has_any_perm(user, f"{kind}s_edit", f"{kind}s_edit_all")
    if action == "transfer":
        return can_assign(user, kind)
    if action in ("assign", "reassign"):  # distribute / (re)assign: a wider tool, needs the assign right + edit-any
        return has_perm(user, f"{kind}s_assign") and has_perm(user, f"{kind}s_edit_all")
    if action == "delete":
        return has_perm(user, f"{kind}s_delete_all")
    if action in ("add_to_segment", "remove_from_segment"):
        return kind == "contact" and has_perm(user, "segments_manage")
    return False


# ---------------------------------------------------------------- segments
# Segments are visible (read-only) to every active user, scoped to the
# contacts they're authorized to see. Creating, editing, deleting a segment,
# and changing who's in it (including the bulk "Add to Segment" action and
# segment-wise staff assignment) is Admin-only.
def can_manage_segments(user):
    return is_admin(user) or has_perm(user, "segments_manage")


def visible_segment_contacts(user, segment):
    return visible_contacts(user).filter(segments=segment)


# ---------------------------------------------------------------- holidays
# The holiday calendar (create / edit / delete / activate / deactivate / list) is
# Admin-only. The views enforce it with @admin_required (a real 403); this helper
# exists for templates and tests so "who may manage holidays" is defined once.
def can_manage_holidays(user):
    return is_admin(user) or has_perm(user, "holidays_manage")
