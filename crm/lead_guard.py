"""
Duplicate-lead protection for Create Lead.

Two layers (both server-side):
  1. create_token  - an exact repeat of the SAME form submission (double click, retry, back button) returns the lead
                     that submission already created. Never creates a second row, never needs a confirmation.
  2. duplicates    - a DIFFERENT submission for the same phone number and the same requirement inside the window
                     (default 72 h) asks the staff member to confirm. They can still save (a customer can really want
                     two things); nothing is silently dropped.
Only leads the person is allowed to see are named in the warning, so it cannot leak another team member's customer.
"""
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from . import access
from .models import Lead, normalize_phone


def guard_enabled():
    return bool(getattr(settings, "CRM_DUPLICATE_LEAD_GUARD", True))


def window():
    return timedelta(hours=float(getattr(settings, "CRM_DUPLICATE_LEAD_WINDOW_HOURS", 72)))


def lead_for_token(token):
    token = (token or "").strip()
    return Lead.objects.filter(create_token=token).first() if token else None


def find_duplicates(user, contact_number, requirement, exclude_pk=None, limit=3):
    """
    Returns (visible_matches:list[Lead], hidden_count:int). `requirement` is a Requirement or None.
    Matches = same normalised phone AND same requirement (id, or the same text for unlinked leads) in the window.
    """
    phone = normalize_phone(contact_number)
    if not phone:
        return [], 0
    since = timezone.now() - window()
    same_req = Q()
    if requirement is not None:
        same_req = Q(requirement_ref_id=requirement.pk) | Q(requirement__iexact=requirement.name)
    qs = Lead.objects.filter(phone_normalized=phone, created_at__gte=since)
    if requirement is not None:
        qs = qs.filter(same_req)
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    total = qs.count()
    if not total:
        return [], 0
    visible = list(access.visible_leads(user).filter(pk__in=qs.values("pk")).order_by("-created_at")[:limit])
    return visible, max(total - len(visible), 0)
