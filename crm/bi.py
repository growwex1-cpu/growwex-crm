"""
Business-intelligence data layer for Reports and Performance Analytics.

Every number here is an aggregate over real CRM rows, built with the SAME definitions the rest of the app uses:

* Lead ownership: ``Lead.assigned_to`` = who handles it (what analytics/staff pages count); ``Lead.created_by`` =
  who entered it. They are different and are reported separately. Contacts belong to ``current_assigned_to``.
* "Contacted" lead = ``last_contacted`` is set. "Interested" / "Not interested" = ``Lead.interest`` (a separate
  field from ``Lead.status``). Pipeline statuses (New ... Rejected) are ``Lead.status``.
* Follow-ups live as columns on Lead/Contact. Pending buckets come from ``followups.actionable_q`` (the same Q the
  dashboard uses). A COMPLETED follow-up is an ``Activity(kind="followup")`` row (written once, atomically, by
  ``followups.complete``), so completion counts and trends are exact for the period.
* Status transitions come from ``Activity(kind="status")`` rows ("Status changed: A -> B"); leads created or
  imported with a status have no transition row, and the report says so.
* The report "cohort" is the leads CREATED inside the selected date range (the same rule analytics already used).

There is no organization / tenant model in this application (one company per deployment), so there is nothing
to isolate between organizations; access is controlled by CRM permissions in the views.

The result of ``build_report`` is plain JSON-able data (dicts / lists / numbers / strings) so it can be cached,
rendered into the pages, polled as JSON and written into PDF / Word / Excel / CSV from one single source.
"""
import datetime
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from django.contrib.auth.models import User
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from tenancy.access import org_users

from . import cache_utils, followups, services
from .models import Activity, Attendance, CallRecord, Contact, Lead, user_label

MAX_RANGE_DAYS = 1100          # ~3 years: bounds every series so a query can never explode
DEFAULT_DAYS = 30
STATUS_LABELS = dict(Lead.STATUS_CHOICES)
CACHE_TTL = 60                 # seconds; also dropped by model signals (cache_utils.REPORT_NAMESPACES)
NAMESPACE = "bi_reports"


# ----------------------------------------------------------------------------- filters
@dataclass(frozen=True)
class Filters:
    start: datetime.date
    end: datetime.date
    staff: int = None
    status: str = ""
    source: str = ""
    grain: str = "day"

    @property
    def days(self):
        return (self.end - self.start).days + 1

    @property
    def prev(self):
        """The equally long period immediately before this one (for honest comparisons)."""
        pend = self.start - datetime.timedelta(days=1)
        return pend - datetime.timedelta(days=self.days - 1), pend

    def key(self):
        return (self.start.isoformat(), self.end.isoformat(), self.staff or "", self.status, self.source, self.grain)

    def as_params(self):
        """Query-string dict that reproduces these filters (used by the export links)."""
        out = {"from": self.start.isoformat(), "to": self.end.isoformat(), "grain": self.grain}
        if self.staff:
            out["staff"] = self.staff
        if self.status:
            out["status"] = self.status
        if self.source:
            out["source"] = self.source
        return out


def _parse_date(value):
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.datetime.strptime(str(value).strip(), fmt).date()
        except (TypeError, ValueError):
            continue
    return None


def parse_filters(params, today=None):
    """
    Validate user-supplied filters. Returns (Filters, errors). Anything invalid falls back to a safe default and
    is reported in ``errors`` - the caller shows it; nothing unvalidated ever reaches a query or a file name.
    """
    today = today or timezone.localdate()
    errors = []
    start = _parse_date(params.get("from")) if params.get("from") else None
    end = _parse_date(params.get("to")) if params.get("to") else None
    if params.get("from") and start is None:
        errors.append("The From date is not a valid date (use DD/MM/YYYY).")
    if params.get("to") and end is None:
        errors.append("The To date is not a valid date (use DD/MM/YYYY).")
    end = end or today
    start = start or (end - datetime.timedelta(days=DEFAULT_DAYS - 1))
    if start > end:
        errors.append("The From date is after the To date, so the default period is shown.")
        end = today
        start = end - datetime.timedelta(days=DEFAULT_DAYS - 1)
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        errors.append(f"The period is limited to {MAX_RANGE_DAYS} days; the most recent {MAX_RANGE_DAYS} days are shown.")
        start = end - datetime.timedelta(days=MAX_RANGE_DAYS - 1)

    staff = None
    raw_staff = str(params.get("staff") or "").strip()
    if raw_staff:
        if raw_staff.isdigit() and org_users().filter(pk=int(raw_staff), staff_profile__isnull=False).exists():
            staff = int(raw_staff)
        else:
            errors.append("That staff member does not exist, so all staff are shown.")
    status = str(params.get("status") or "").strip()
    if status and status not in STATUS_LABELS:
        errors.append("Unknown lead status, so all statuses are shown.")
        status = ""
    source = str(params.get("source") or "").strip()[:100]
    days = (end - start).days + 1
    grain = str(params.get("grain") or "").strip()
    if grain not in ("day", "week", "month"):
        grain = "day" if days <= 45 else ("week" if days <= 200 else "month")
    return Filters(start, end, staff, status, source, grain), errors


# ----------------------------------------------------------------------------- querysets
def rng(field, start, end):
    """
    Filter kwargs for "this local calendar day range". Uses plain datetime bounds (>= start of first day, < start of
    the day after the last) instead of ``__date``: same result in the current time zone, but it can use an index and
    avoids a per-row date conversion in the database.
    """
    tz = timezone.get_current_timezone()
    lo = timezone.make_aware(datetime.datetime.combine(start, datetime.time.min), tz)
    hi = timezone.make_aware(datetime.datetime.combine(end + datetime.timedelta(days=1), datetime.time.min), tz)
    return {f"{field}__gte": lo, f"{field}__lt": hi}


def lead_cohort(f, use_status=True):
    qs = Lead.objects.filter(**rng("created_at", f.start, f.end))
    if f.staff:
        qs = qs.filter(assigned_to_id=f.staff)
    if f.source:
        qs = qs.filter(source=f.source)
    if use_status and f.status:
        qs = qs.filter(status=f.status)
    return qs


def _lead_cohort_range(f, start, end):
    qs = Lead.objects.filter(**rng("created_at", start, end))
    if f.staff:
        qs = qs.filter(assigned_to_id=f.staff)
    if f.source:
        qs = qs.filter(source=f.source)
    if f.status:
        qs = qs.filter(status=f.status)
    return qs


def contact_scope(f, start=None, end=None, ranged=True):
    qs = Contact.objects.filter(is_deleted=False)
    if ranged:
        qs = qs.filter(**rng("created_at", start or f.start, end or f.end))
    if f.staff:
        qs = qs.filter(current_assigned_to_id=f.staff)
    if f.source:
        qs = qs.filter(source=f.source)
    return qs


def completions(f, start=None, end=None):
    """Follow-ups marked done in the period (Activity rows), optionally by one staff member."""
    qs = Activity.objects.filter(kind="followup", **rng("created_at", start or f.start, end or f.end))
    if f.staff:
        qs = qs.filter(actor_id=f.staff)
    return qs


# ----------------------------------------------------------------------------- series helpers
def _bucket_start(d, grain):
    if grain == "week":
        return d - datetime.timedelta(days=d.weekday())
    if grain == "month":
        return d.replace(day=1)
    return d


def _next_bucket(d, grain):
    if grain == "week":
        return d + datetime.timedelta(days=7)
    if grain == "month":
        return (d.replace(day=28) + datetime.timedelta(days=4)).replace(day=1)
    return d + datetime.timedelta(days=1)


def _label(d, grain):
    if grain == "month":
        return d.strftime("%b %Y")
    if grain == "week":
        return "Wk " + d.strftime("%d %b")
    return d.strftime("%d %b")


def bucket_axis(f):
    """All bucket start dates between start and end, so empty periods show as zeros (never as gaps)."""
    cur, out = _bucket_start(f.start, f.grain), []
    while cur <= f.end:
        out.append(cur)
        cur = _next_bucket(cur, f.grain)
    return out


def _series(f, rows, axis=None):
    """rows: iterable of (date, n) -> {'labels': [...], 'values': [...]} on the full axis."""
    axis = axis or bucket_axis(f)
    acc = Counter()
    for d, n in rows:
        if d is not None:
            acc[_bucket_start(d, f.grain)] += n
    return {"labels": [_label(d, f.grain) for d in axis], "values": [acc.get(d, 0) for d in axis]}


def _daily(qs, field="created_at"):
    return qs.order_by().annotate(d=TruncDate(field)).values_list("d").annotate(n=Count("id")).values_list("d", "n")


def _pct(part, whole):
    return round(part * 100.0 / whole, 1) if whole else None


def _delta(cur, prev):
    """Percentage change vs the previous period, or None when the previous period has no data to compare to."""
    return round((cur - prev) * 100.0 / prev, 1) if prev else None


def _fmt_duration(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else (f"{m}m {s:02d}s" if m else f"{s}s")


# ----------------------------------------------------------------------------- sections
def kpis(f, fu=None, comp_rows=None):
    cohort = lead_cohort(f)
    a = cohort.order_by().aggregate(
        total=Count("id"),
        new=Count("id", filter=Q(status=Lead.STATUS_NEW)),
        contacted=Count("id", filter=Q(last_contacted__isnull=False)),
        interested=Count("id", filter=Q(interest=Lead.INTEREST_INTERESTED)),
        not_interested=Count("id", filter=Q(interest=Lead.INTEREST_NOT_INTERESTED)),
        docs_pending=Count("id", filter=Q(status=Lead.STATUS_DOCS_PENDING)),
        docs_complete=Count("id", filter=Q(status=Lead.STATUS_DOCS_COMPLETE)),
        meeting=Count("id", filter=Q(status=Lead.STATUS_MEETING_REQUESTED)),
        processing=Count("id", filter=Q(status=Lead.STATUS_PROCESSING)),
        approved=Count("id", filter=Q(status=Lead.STATUS_APPROVED)),
        rejected=Count("id", filter=Q(status=Lead.STATUS_REJECTED)),
    )
    pstart, pend = f.prev
    p = _lead_cohort_range(f, pstart, pend).order_by().aggregate(
        total=Count("id"), approved=Count("id", filter=Q(status=Lead.STATUS_APPROVED)),
        contacted=Count("id", filter=Q(last_contacted__isnull=False)))
    contacts_period = contact_scope(f).count()
    contacts_prev = contact_scope(f, pstart, pend).count()
    contacts_all = contact_scope(f, ranged=False).count()

    fu = fu or kpis_followups(f, comp_rows)
    due_today, overdue, upcoming = fu["today"], fu["overdue"], fu["upcoming"]
    done = fu["completed"]
    done_prev = completions(f, pstart, pend).count()

    return {
        "total_leads": a["total"], "new": a["new"], "contacted": a["contacted"], "interested": a["interested"],
        "not_interested": a["not_interested"], "docs_pending": a["docs_pending"], "docs_complete": a["docs_complete"],
        "meeting": a["meeting"], "processing": a["processing"], "approved": a["approved"], "rejected": a["rejected"],
        "contacts_period": contacts_period, "contacts_total": contacts_all,
        "fu_today": due_today, "fu_overdue": overdue, "fu_upcoming": upcoming,
        "fu_pending": due_today + overdue + upcoming, "fu_completed": done,
        "fu_total": due_today + overdue + upcoming + done,
        "prev": {"total_leads": p["total"], "approved": p["approved"], "contacted": p["contacted"],
                 "contacts_period": contacts_prev, "fu_completed": done_prev},
        "delta": {"total_leads": _delta(a["total"], p["total"]), "approved": _delta(a["approved"], p["approved"]),
                  "contacted": _delta(a["contacted"], p["contacted"]),
                  "contacts_period": _delta(contacts_period, contacts_prev),
                  "fu_completed": _delta(done, done_prev)},
        "rates": {
            "contact_rate": _pct(a["contacted"], a["total"]),
            "interest_rate": _pct(a["interested"], a["total"]),
            "approval_rate": _pct(a["approved"], a["approved"] + a["rejected"]),   # decided leads only
            "lead_to_approved": _pct(a["approved"], a["total"]),
            "rejection_rate": _pct(a["rejected"], a["total"]),
        },
    }


def _lead_followup_scope(f):
    qs = Lead.objects.all()
    if f.staff:
        qs = qs.filter(assigned_to_id=f.staff)
    if f.source:
        qs = qs.filter(source=f.source)
    if f.status:
        qs = qs.filter(status=f.status)
    return qs


def _contact_followup_scope(f):
    return contact_scope(f, ranged=False)


def status_distribution(f):
    counts = dict(lead_cohort(f).order_by().values_list("status").annotate(c=Count("id")))
    total = sum(counts.values())
    rows = [{"key": k, "label": label, "value": counts.get(k, 0), "percent": _pct(counts.get(k, 0), total)}
            for k, label in Lead.STATUS_CHOICES]
    return {"total": total, "rows": rows}


def lead_trend(f):
    axis = bucket_axis(f)
    cur = _series(f, _daily(lead_cohort(f)), axis)
    pstart, pend = f.prev
    prev_rows = list(_daily(_lead_cohort_range(f, pstart, pend)))
    prev_total = sum(n for _, n in prev_rows)
    # previous period shifted onto the current axis day-by-day (only meaningful for the day grain)
    prev_series = None
    if f.grain == "day" and prev_total:
        shift = (f.start - pstart).days
        prev_series = _series(f, [(d + datetime.timedelta(days=shift), n) for d, n in prev_rows], axis)["values"]
    return {"grain": f.grain, "labels": cur["labels"], "values": cur["values"], "total": sum(cur["values"]),
            "prev_values": prev_series, "prev_total": prev_total}


def lead_status_trend(f):
    """Leads created per period, split by their CURRENT status (stacked trend)."""
    axis = bucket_axis(f)
    acc = defaultdict(Counter)
    qs = lead_cohort(f).order_by().annotate(d=TruncDate("created_at")).values_list("d", "status").annotate(n=Count("id"))
    for d, status, n in qs:
        acc[status][_bucket_start(d, f.grain)] += n
    series = [{"key": k, "label": label, "values": [acc[k].get(d, 0) for d in axis]}
              for k, label in Lead.STATUS_CHOICES if acc.get(k)]
    return {"labels": [_label(d, f.grain) for d in axis], "series": series}


def conversion_trend(f):
    """Per creation period: share of that period's leads that are Approved now (cohort conversion rate)."""
    axis = bucket_axis(f)
    tot, appr = Counter(), Counter()
    qs = lead_cohort(f).order_by().annotate(d=TruncDate("created_at")).values_list("d").annotate(
        n=Count("id"), a=Count("id", filter=Q(status=Lead.STATUS_APPROVED)))
    for d, n, a in qs:
        b = _bucket_start(d, f.grain)
        tot[b] += n
        appr[b] += a
    return {"labels": [_label(d, f.grain) for d in axis],
            "values": [(_pct(appr[d], tot[d]) if tot[d] else None) for d in axis],
            "counts": [tot[d] for d in axis]}


def funnel(f):
    cohort = services.annotate_doc_progress(lead_cohort(f))
    a = cohort.order_by().aggregate(
        created=Count("id"),
        contacted=Count("id", filter=Q(last_contacted__isnull=False)),
        interested=Count("id", filter=Q(interest=Lead.INTEREST_INTERESTED)),
        docs=Count("id", filter=Q(docs_total__gt=0, docs_received__gte=F("docs_total"))),
        approved=Count("id", filter=Q(status=Lead.STATUS_APPROVED)),
    )
    stages = [("Leads created", a["created"]), ("Contacted", a["contacted"]), ("Interested", a["interested"]),
              ("Document checklist complete", a["docs"]), ("Approved", a["approved"])]
    base = a["created"]
    return {"total": base, "stages": [{"label": l, "value": v, "percent": _pct(v, base)} for l, v in stages],
            "note": "Each milestone is counted independently from the leads created in the period "
                    "(a lead can reach a later milestone without an earlier one being recorded)."}


_TRANSITION = re.compile(r"^Status changed:\s*(.+?)\s*→\s*(.+?)\s*$")


def transitions(f):
    qs = Activity.objects.filter(kind="status", **rng("created_at", f.start, f.end))
    if f.staff:
        qs = qs.filter(lead__assigned_to_id=f.staff)
    if f.source:
        qs = qs.filter(lead__source=f.source)
    counts, appr_rej = Counter(), defaultdict(Counter)
    axis = bucket_axis(f)
    for msg, d, n in qs.order_by().annotate(d=TruncDate("created_at")).values_list("message", "d").annotate(n=Count("id")):
        m = _TRANSITION.match(msg or "")
        if not m:
            continue
        frm, to = m.group(1), m.group(2)
        counts[(frm, to)] += n
        if to in ("Approved", "Rejected"):
            appr_rej[to][_bucket_start(d, f.grain)] += n
    rows = [{"from": a, "to": b, "count": n} for (a, b), n in counts.most_common(15)]
    return {
        "total": sum(counts.values()), "rows": rows,
        "approvals": {"labels": [_label(d, f.grain) for d in axis],
                      "approved": [appr_rej["Approved"].get(d, 0) for d in axis],
                      "rejected": [appr_rej["Rejected"].get(d, 0) for d in axis]},
        "note": "From the status-change history. Leads created or imported with a status have no transition entry.",
    }


def followup_stats(f, fu=None, comp_rows=None):
    comp_rows = list(_daily(completions(f))) if comp_rows is None else comp_rows
    k = fu or kpis_followups(f, comp_rows)
    comp = _series(f, comp_rows, bucket_axis(f))
    return {**k, "completion_trend": comp, "completed_total": sum(comp["values"])}


def kpis_followups(f, comp_rows=None):
    today = timezone.localdate()
    fl = followups.counts(_lead_followup_scope(f), today)
    fc = followups.counts(_contact_followup_scope(f), today)
    out = {"today": fl["today"] + fc["today"], "overdue": fl["overdue"] + fc["overdue"],
           "upcoming": fl["upcoming"] + fc["upcoming"],
           "completed": sum(n for _, n in comp_rows) if comp_rows is not None else completions(f).count()}
    out["lead"] = {"today": fl["today"], "overdue": fl["overdue"], "upcoming": fl["upcoming"]}
    out["contact"] = {"today": fc["today"], "overdue": fc["overdue"], "upcoming": fc["upcoming"]}
    return out


def contact_stats(f):
    base = contact_scope(f)
    status_counts = dict(base.order_by().values_list("status").annotate(c=Count("id")))
    total = sum(status_counts.values())
    converted = status_counts.get(Contact.STATUS_CONVERTED, 0)
    axis = bucket_axis(f)
    created = _series(f, _daily(base), axis)
    # contacts that became leads: Leads that point at a contact, created in the period
    lead_from_contact = Lead.objects.filter(contact__isnull=False, **rng("created_at", f.start, f.end))
    if f.staff:
        lead_from_contact = lead_from_contact.filter(contact__current_assigned_to_id=f.staff)
    conv = _series(f, _daily(lead_from_contact), axis)
    return {
        "total_period": total, "total_all": contact_scope(f, ranged=False).count(), "converted": converted,
        "conversion_rate": _pct(converted, total),
        "statuses": [{"key": k, "label": l, "value": status_counts.get(k, 0)} for k, l in Contact.STATUS_CHOICES],
        "created_trend": created, "converted_trend": conv, "converted_leads_period": sum(conv["values"]),
    }


def activity_trend(f):
    qs = Activity.objects.filter(**rng("created_at", f.start, f.end))
    if f.staff:
        qs = qs.filter(actor_id=f.staff)
    s = _series(f, _daily(qs), bucket_axis(f))
    return {**s, "total": sum(s["values"])}


def staff_rows(f, caps):
    """One row per telecaller, all figures grouped per user in a handful of aggregate queries."""
    users = org_users().select_related("staff_profile").filter(staff_profile__role="staff").order_by("first_name", "username")
    if f.staff:
        users = users.filter(pk=f.staff)
    users = list(users)
    ids = [u.pk for u in users]
    today = timezone.localdate()

    leads = services.annotate_doc_progress(lead_cohort(f).filter(assigned_to_id__in=ids))
    l_rows = {r["assigned_to"]: r for r in leads.order_by().values("assigned_to").annotate(
        assigned=Count("id"),
        contacted=Count("id", filter=Q(last_contacted__isnull=False)),
        interested=Count("id", filter=Q(interest=Lead.INTEREST_INTERESTED)),
        not_interested=Count("id", filter=Q(interest=Lead.INTEREST_NOT_INTERESTED)),
        docs_pending=Count("id", filter=Q(status=Lead.STATUS_DOCS_PENDING)),
        docs_complete=Count("id", filter=Q(docs_total__gt=0, docs_received__gte=F("docs_total"))),
        processing=Count("id", filter=Q(status=Lead.STATUS_PROCESSING)),
        approved=Count("id", filter=Q(status=Lead.STATUS_APPROVED)),
        rejected=Count("id", filter=Q(status=Lead.STATUS_REJECTED)),
    )}
    created = {r["created_by"]: r["n"] for r in Lead.objects.filter(
        created_by_id__in=ids, **rng("created_at", f.start, f.end)).order_by().values(
        "created_by").annotate(n=Count("id"))}
    contacts = {r["current_assigned_to"]: r for r in contact_scope(f).filter(current_assigned_to_id__in=ids).order_by().values(
        "current_assigned_to").annotate(assigned=Count("id"),
                                        converted=Count("id", filter=Q(status=Contact.STATUS_CONVERTED)))}
    done = {r["actor"]: r["n"] for r in Activity.objects.filter(
        kind="followup", actor_id__in=ids, **rng("created_at", f.start, f.end)).order_by().values(
        "actor").annotate(n=Count("id"))}
    ok_l, ok_c = followups.actionable_q(Lead), followups.actionable_q(Contact)
    od_l = {r["assigned_to"]: r["n"] for r in Lead.objects.filter(assigned_to_id__in=ids).filter(
        ok_l, next_followup_date__lt=today).order_by().values("assigned_to").annotate(n=Count("id"))}
    od_c = {r["current_assigned_to"]: r["n"] for r in Contact.objects.filter(
        is_deleted=False, current_assigned_to_id__in=ids).filter(ok_c, next_followup_date__lt=today).order_by().values(
        "current_assigned_to").annotate(n=Count("id"))}

    calls, att = {}, {}
    if caps.get("calls"):
        calls = {r["staff"]: r for r in CallRecord.objects.filter(
            staff_id__in=ids, **rng("started_at", f.start, f.end)).order_by().values("staff").annotate(
            total=Count("id"), answered=Count("id", filter=Q(status=CallRecord.STATUS_ANSWERED)),
            talk=Sum("duration_seconds", filter=Q(status=CallRecord.STATUS_ANSWERED)))}
    if caps.get("attendance"):
        att = {r["user"]: r for r in Attendance.objects.filter(
            user_id__in=ids, work_date__gte=f.start, work_date__lte=f.end).order_by().values("user").annotate(
            days=Count("id"), ended=Count("id", filter=Q(end_time__isnull=False)),
            worked=Sum("worked_duration", filter=Q(end_time__isnull=False)))}

    out = []
    for u in users:
        l, c = l_rows.get(u.pk, {}), contacts.get(u.pk, {})
        g = lambda d, k: d.get(k, 0) or 0  # noqa: E731
        row = {
            "id": u.pk, "name": user_label(u), "active": u.staff_profile.is_account_active,
            "leads_assigned": g(l, "assigned"), "leads_created": created.get(u.pk, 0),
            "contacted": g(l, "contacted"), "interested": g(l, "interested"), "not_interested": g(l, "not_interested"),
            "docs_pending": g(l, "docs_pending"), "docs_complete": g(l, "docs_complete"),
            "processing": g(l, "processing"), "approved": g(l, "approved"), "rejected": g(l, "rejected"),
            "contacts_assigned": g(c, "assigned"), "contacts_converted": g(c, "converted"),
            "fu_done": done.get(u.pk, 0), "fu_overdue": od_l.get(u.pk, 0) + od_c.get(u.pk, 0),
            "contact_rate": _pct(g(l, "contacted"), g(l, "assigned")),
            "approval_rate": _pct(g(l, "approved"), g(l, "approved") + g(l, "rejected")),
        }
        if caps.get("calls"):
            cr = calls.get(u.pk, {})
            row.update(calls_total=g(cr, "total"), calls_answered=g(cr, "answered"), talk_seconds=g(cr, "talk"),
                       talk_label=_fmt_duration(g(cr, "talk")))
        if caps.get("attendance"):
            ar = att.get(u.pk, {})
            worked = ar.get("worked")
            secs = worked.total_seconds() if worked else 0
            row.update(att_days=g(ar, "days"), att_hours=round(secs / 3600, 1),
                       att_avg_hours=round(secs / 3600 / ar["ended"], 1) if ar.get("ended") else None)
        out.append(row)
    return out


def staff_trend(f, comp_rows=None):
    """Team productivity per period: leads created vs follow-ups completed (one staff member when filtered)."""
    axis = bucket_axis(f)
    base = Lead.objects.filter(**rng("created_at", f.start, f.end))
    if f.staff:
        base = base.filter(created_by_id=f.staff)
    created = _series(f, _daily(base), axis)
    comp = _series(f, list(_daily(completions(f))) if comp_rows is None else comp_rows, axis)
    return {"labels": created["labels"], "leads_created": created["values"], "fu_completed": comp["values"]}


def source_options():
    return list(Lead.objects.exclude(source="").order_by().values_list("source", flat=True).distinct()[:200])


def kpi_cards(rep):
    """The 15 headline cards (label, value, honest sub-text, optional comparison and sparkline)."""
    k = rep["kpis"]
    r, d = k["rates"], k["delta"]

    def pct_of(v):
        return None if v is None else f"{v}% of leads"
    return [
        {"key": "total_leads", "label": "Total Leads", "value": k["total_leads"], "delta": d["total_leads"],
         "spark": rep["trend"]["values"], "sub": "created in the period"},
        {"key": "new", "label": "New Leads", "value": k["new"], "sub": "status New"},
        {"key": "contacted", "label": "Contacted Leads", "value": k["contacted"], "delta": d["contacted"],
         "sub": pct_of(r["contact_rate"])},
        {"key": "interested", "label": "Interested Leads", "value": k["interested"], "sub": pct_of(r["interest_rate"])},
        {"key": "not_interested", "label": "Not Interested Leads", "value": k["not_interested"], "tone": "muted"},
        {"key": "docs_pending", "label": "Documents Pending", "value": k["docs_pending"], "sub": "status Documents Pending"},
        {"key": "docs_complete", "label": "Documents Complete", "value": k["docs_complete"], "sub": "status Documents Complete"},
        {"key": "meeting", "label": "Meeting Requested", "value": k["meeting"]},
        {"key": "processing", "label": "Processing", "value": k["processing"]},
        {"key": "approved", "label": "Approved", "value": k["approved"], "delta": d["approved"], "tone": "good",
         "sub": None if r["lead_to_approved"] is None else f"{r['lead_to_approved']}% of leads"},
        {"key": "rejected", "label": "Rejected", "value": k["rejected"], "tone": "bad",
         "sub": None if r["rejection_rate"] is None else f"{r['rejection_rate']}% of leads"},
        {"key": "contacts_total", "label": "Total Contacts", "value": k["contacts_total"], "delta": d["contacts_period"],
         "spark": rep["contacts"]["created_trend"]["values"], "sub": f"{k['contacts_period']} added in the period"},
        {"key": "fu_total", "label": "Total Follow-ups", "value": k["fu_total"], "sub": "pending now + completed in period"},
        {"key": "fu_completed", "label": "Completed Follow-ups", "value": k["fu_completed"], "delta": d["fu_completed"],
         "tone": "good", "spark": rep["followups"]["completion_trend"]["values"]},
        {"key": "fu_overdue", "label": "Overdue Follow-ups", "value": k["fu_overdue"], "tone": "bad" if k["fu_overdue"] else "muted",
         "sub": f"{k['fu_today']} due today · {k['fu_upcoming']} upcoming"},
    ]


# ----------------------------------------------------------------------------- the whole report
def capabilities_for(user):
    from . import access
    return {
        "leads_detail": access.has_perm(user, "leads_export"),
        "contacts_detail": access.has_perm(user, "contacts_export"),
        "calls": access.has_perm(user, "calling_view"),
        "attendance": access.has_perm(user, "attendance_view_all"),
    }


def build_report(f, caps=None):
    caps = caps or {}
    cap_key = tuple(sorted(k for k, v in caps.items() if v))
    return cache_utils.cached(NAMESPACE, f.key() + cap_key, CACHE_TTL, lambda: _build(f, caps))


def _build(f, caps):
    comp_rows = list(_daily(completions(f)))          # one query shared by KPIs, follow-up stats and staff trend
    fu = kpis_followups(f, comp_rows)
    k = kpis(f, fu, comp_rows)
    now = timezone.localtime()
    trend = lead_trend(f)
    rep = {
        "generated_at": now.strftime("%d/%m/%Y %H:%M"), "generated_iso": now.isoformat(timespec="seconds"),
        "period": {"from": f.start.isoformat(), "to": f.end.isoformat(), "days": f.days, "grain": f.grain,
                   "label": f"{f.start:%d %b %Y} – {f.end:%d %b %Y}",
                   "prev_label": "{:%d %b %Y} – {:%d %b %Y}".format(*f.prev)},
        "filters": {"staff": f.staff, "status": f.status, "source": f.source,
                    "staff_label": user_label(org_users().get(pk=f.staff)) if f.staff else "All staff",
                    "status_label": STATUS_LABELS.get(f.status, "All statuses"), "source_label": f.source or "All sources"},
        "kpis": k, "status": status_distribution(f), "trend": trend, "status_trend": lead_status_trend(f),
        "conversion_trend": conversion_trend(f), "funnel": funnel(f), "transitions": transitions(f),
        "followups": followup_stats(f, fu, comp_rows), "contacts": contact_stats(f), "activity": activity_trend(f),
        "staff": staff_rows(f, caps), "staff_trend": staff_trend(f, comp_rows), "caps": dict(caps),
    }
    rep["cards"] = kpi_cards(rep)
    rep["approved_vs_rejected"] = {"approved": k["approved"], "rejected": k["rejected"],
                                   "rate": k["rates"]["approval_rate"]}
    return rep
