"""
Single source of truth for follow-up rules, shared by Leads and Contacts.

Follow-ups stay as columns on Lead and Contact (no shared model, no new table). This module only holds
the *rules* so every page, count and form agrees:

* status constants (``PENDING`` / ``DONE``; Lead.FOLLOWUP_* and Contact.FOLLOWUP_* are the same values),
* which records are *actionable* (``actionable_q``): a pending follow-up with a date, on a record that
  is not in a terminal state,
* how saving a follow-up form changes ``followup_status`` (``schedule_status``),
* uniform dashboard rows for leads and contacts (``item``).

Terminal states (the record leaves every actionable queue; nothing is deleted or rewritten, and the
stored follow-up date/status/history stay intact, so the record re-enters the queue by itself if its
status is ever changed back):

* Lead  — ``interest == not_interested`` or ``status == rejected`` (the WHOLE application was rejected;
          an individual document being unreceived/rejected is a checklist matter and plays no part here).
* Contact — ``status == not_interested``; ``status == converted`` (the person now lives on as a Lead, whose own
            follow-up is the one that counts, so the old Contact row must not double-count them); and any
            legacy soft-deleted row (``is_deleted``).

Completing a follow-up (``complete``) is one atomic compare-and-set on the stored row, so a double click or two
simultaneous submits complete it once, log it once, and the second caller is told it was already done.
"""
from datetime import timedelta

from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone

from .models import Contact, Lead

PENDING = "pending"
DONE = "done"


def terminal_q(model):
    """Q matching records that must NOT appear in actionable follow-up queues."""
    if model is Lead:
        return Q(interest=Lead.INTEREST_NOT_INTERESTED) | Q(status=Lead.STATUS_REJECTED)
    if model is Contact:
        return (Q(status=Contact.STATUS_NOT_INTERESTED) | Q(status=Contact.STATUS_CONVERTED)
                | Q(is_deleted=True))
    raise TypeError(f"No follow-up rules for {model!r}")


def actionable_q(model):
    """Pending follow-up, with a date, on a non-terminal record."""
    return Q(followup_status=PENDING, next_followup_date__isnull=False) & ~terminal_q(model)


def actionable(qs):
    """Narrow a (already permission-scoped) Lead/Contact queryset to actionable follow-ups."""
    return qs.filter(actionable_q(qs.model))


def counts(qs, today, week_days=7):
    """
    Row total + actionable buckets from ONE aggregate. Every dashboard number and list is derived from
    ``actionable_q`` so counts and lists can never disagree.
    """
    ok = actionable_q(qs.model)
    return qs.order_by().aggregate(
        total=Count("id"),
        today=Count("id", filter=ok & Q(next_followup_date=today)),
        overdue=Count("id", filter=ok & Q(next_followup_date__lt=today)),
        upcoming=Count("id", filter=ok & Q(next_followup_date__gt=today)),
        week=Count("id", filter=ok & Q(next_followup_date__gt=today,
                                       next_followup_date__lte=today + timedelta(days=week_days))),
    )


def is_actionable(obj):
    """
    Python twin of ``actionable_q`` for ONE already-loaded Lead/Contact (used to decide whether to render a
    Mark Done button). Kept next to the Q so the two cannot drift; tests assert they agree on every status.
    """
    if obj.followup_status != PENDING or obj.next_followup_date is None:
        return False
    if isinstance(obj, Contact):
        return not (obj.is_deleted or obj.status in (Contact.STATUS_NOT_INTERESTED, Contact.STATUS_CONVERTED))
    return not (obj.interest == Lead.INTEREST_NOT_INTERESTED or obj.status == Lead.STATUS_REJECTED)


COMPLETED = "completed"
ALREADY_DONE = "already_done"
NOT_ELIGIBLE = "not_eligible"


def complete(obj, actor):
    """
    Mark ``obj``'s follow-up done. Returns ``COMPLETED``, ``ALREADY_DONE`` or ``NOT_ELIGIBLE``.

    The write is ONE conditional UPDATE (pending + dated + non-terminal), so of two simultaneous submits only one
    changes the row and only that one writes the history entry; the other is told ``ALREADY_DONE``. The
    completion time is ``last_contacted`` (same as before) and the permanent record - who, when, which due date -
    is the Activity row, which is never edited or removed. The scheduled date, notes and any earlier history
    are left untouched. The caller is responsible for permission checks.
    """
    from . import services  # lazy: services must not be imported while this module loads

    model = type(obj)
    now = timezone.now()
    due = obj.next_followup_date
    with transaction.atomic():
        changed = actionable(model.objects.filter(pk=obj.pk)).update(
            followup_status=DONE, last_contacted=now, updated_at=now)
        if changed:
            target = {"contact": obj} if isinstance(obj, Contact) else {"lead": obj}
            services.log_activity(actor, "followup",
                                  f"Follow-up marked done (was due {due:%d/%m/%Y})" if due else "Follow-up marked done",
                                  **target)
    if changed:
        obj.followup_status, obj.last_contacted = DONE, now
        return COMPLETED
    current = model.objects.filter(pk=obj.pk).values_list("followup_status", flat=True).first()
    if current == DONE:
        obj.followup_status = DONE
        return ALREADY_DONE
    return NOT_ELIGIBLE


def flash(request, outcome):
    """Clear success / info / failure feedback for a ``complete()`` outcome (one wording everywhere)."""
    from django.contrib import messages

    if outcome == COMPLETED:
        messages.success(request, "Follow-up marked done.")
    elif outcome == ALREADY_DONE:
        messages.info(request, "That follow-up was already marked done - nothing was changed.")
    else:
        messages.error(request, "This follow-up can't be completed: it isn't pending, or the record is "
                                "Not Interested, rejected or converted.")


def schedule_status(current_status, old_date, old_time, new_date, new_time):
    """
    The ``followup_status`` to store when a follow-up form is saved.

    * no date                        -> ""        (follow-up cleared)
    * date or time CHANGED           -> pending   (the user explicitly scheduled a new follow-up)
    * unchanged and already done     -> done      (editing notes/other fields never reopens it)
    * unchanged otherwise            -> pending   (a dated follow-up saved with no status yet)
    """
    if not new_date:
        return ""
    if new_date != old_date or new_time != old_time:
        return PENDING
    return DONE if current_status == DONE else PENDING


def apply_schedule(obj, new_date, new_time):
    """Set date, time and the resulting status on a Lead/Contact instance (caller saves). Returns the status."""
    status = schedule_status(obj.followup_status, obj.next_followup_date, obj.next_followup_time, new_date, new_time)
    obj.next_followup_date, obj.next_followup_time, obj.followup_status = new_date, new_time, status
    return status


def item(obj, user=None):
    """
    One uniform row for dashboard lists (leads and contacts side by side).

    ``can_complete`` is True only when the row is actionable AND ``user`` holds followups_complete AND may edit that record, so templates
    never offer Mark Done to someone whose POST would be refused (e.g. a read-only referrer).
    """
    from . import access  # lazy: keeps this module importable before the app registry is ready

    is_contact = isinstance(obj, Contact)
    can_edit = False
    if user is not None:
        # Same two gates the followup_complete view enforces: the role must hold followups_complete AND the user
        # must be allowed to edit this record; otherwise the button would only lead to a 403.
        can_edit = access.has_perm(user, "followups_complete") and (
            access.can_edit_contact(user, obj) if is_contact else access.can_edit_lead(user, obj))
    return {
        "kind": "contact" if is_contact else "lead",
        "pk": obj.pk,
        "ident": "" if is_contact else obj.display_id,
        "name": obj.name if is_contact else obj.customer_name,
        "phone": obj.phone if is_contact else obj.contact_number,
        "owner": obj.current_assigned_to if is_contact else obj.assigned_to,
        "date": obj.next_followup_date,
        "time": obj.next_followup_time,
        "notes": obj.followup_notes,
        "status": obj.followup_status,
        "status_label": "Pending" if obj.followup_status == PENDING else ("Done" if obj.followup_status == DONE else ""),
        "record_status": obj.get_status_display(),
        "can_complete": bool(can_edit and is_actionable(obj)),
    }


def merged_items(leads, contacts, limit, user=None, **date_filter):
    """
    Soonest-first actionable follow-ups across Leads AND Contacts, from the caller's already
    permission-scoped querysets (so staff only ever see their own). ``date_filter`` narrows the date,
    e.g. ``next_followup_date__lte=today``. Each record is one row (a Lead and a Contact are different
    people-records, never the same row twice); one query per model, owners via select_related.
    """
    rows = []
    for qs, owner in ((leads, "assigned_to"), (contacts, "current_assigned_to")):
        rows += list(actionable(qs).filter(**date_filter).select_related(owner)
                     .order_by("next_followup_date", "next_followup_time", "id")[:limit])
    rows.sort(key=lambda o: (o.next_followup_date, o.next_followup_time is None, o.next_followup_time or 0, o.pk))
    return [item(o, user) for o in rows[:limit]]
