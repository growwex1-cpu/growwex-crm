"""
Everything the dashboard shows beyond the original counts, computed from REAL rows only.

Rules this module follows:
* every query starts from the caller's already-authorised ``leads`` queryset (``access.visible_leads``), so
  nothing here can widen what a staff member is allowed to see;
* aggregates are combined into as few queries as possible (one for all KPI numbers, one for stage counts and
  loan values, one for the trend, one for sources) instead of one query per widget;
* nothing is invented: a metric that cannot be calculated from stored data (revenue, approval dates, ...) is
  simply not produced. ``loan_amount`` is the amount requested on a lead, so it is labelled as loan value and
  never as revenue.
"""
from collections import OrderedDict
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncDate, TruncMonth
from django.utils import timezone
from tenancy.access import org_users

from . import followups
from .models import Activity, CallRecord, Contact, Lead, user_label

PERIODS = OrderedDict([
    ("7", (7, "Last 7 days", "7D")),
    ("30", (30, "Last 30 days", "30D")),
    ("90", (90, "Last 90 days", "90D")),
    ("365", (365, "Last 12 months", "12M")),
])
DEFAULT_PERIOD = "30"
ACTIVE_EXCLUDED = (Lead.STATUS_APPROVED, Lead.STATUS_REJECTED)
UNSPECIFIED_SOURCE = "Not specified"


def resolve_period(raw):
    key = raw if raw in PERIODS else DEFAULT_PERIOD
    days, label, short = PERIODS[key]
    return {"key": key, "days": days, "label": label, "short": short}


def _month_start(d, back=0):
    """First day of the month ``back`` months before ``d``."""
    y, m = d.year, d.month - back
    while m <= 0:
        m += 12
        y -= 1
    return d.replace(year=y, month=m, day=1)


def _ranges(period, today):
    """(start, prev_start, prev_end, monthly) for the selected period. 12 months uses whole calendar months."""
    if period["key"] == "365":
        start = _month_start(today, 11)
        prev_start = _month_start(today, 23)
        return start, prev_start, start - timedelta(days=1), True
    start = today - timedelta(days=period["days"] - 1)
    prev_start = start - timedelta(days=period["days"])
    return start, prev_start, start - timedelta(days=1), False


def _pct_change(cur, prev):
    if not prev:
        return None
    return round((cur - prev) * 100 / prev, 1)


def sparkline(values, width=100, height=32, pad=3):
    """SVG polyline points for a tiny trend line, or '' when there is nothing to draw."""
    if len(values) < 2 or not any(values):
        return ""
    top = max(values) or 1
    step = (width - 2 * pad) / (len(values) - 1)
    pts = []
    for i, v in enumerate(values):
        x = pad + i * step
        y = height - pad - (v / top) * (height - 2 * pad)
        pts.append(f"{x:.1f},{y:.1f}")
    return " ".join(pts)


def _bucket_series(rows, buckets, key="n"):
    got = {r["b"]: r[key] for r in rows}
    return [got.get(b, 0) for b in buckets]


def spark_parts(values, width=100, height=32, pad=3):
    """
    Everything the template needs to draw one KPI sparkline, from REAL per-bucket counts.

    * ``points`` / ``area``: SVG polyline / filled polygon, scaled from zero to the series maximum so the
      shape is honest (a flat run of zeros is never stretched into a fake trend);
    * ``empty``: True when every bucket is zero. A neutral flat baseline is drawn instead of a trend, so
      all four cards keep the same height and nothing is implied that the data does not show;
    * ``total``: sum of the buckets (used for the accessible description).
    """
    n = len(values)
    base_y = height - pad
    if n < 2 or not any(values):
        flat = f"{pad:.1f},{base_y:.1f} {width - pad:.1f},{base_y:.1f}"
        return {"points": flat, "area": "", "empty": True, "total": sum(values), "values": list(values)}
    pts = sparkline(values, width, height, pad)
    first_x, last_x = pad, width - pad
    return {"points": pts, "area": f"{first_x:.1f},{base_y:.1f} {pts} {last_x:.1f},{base_y:.1f}",
            "empty": False, "total": sum(values), "values": list(values)}


def build(user, leads, admin, today, period, base_stats, contacts=None):
    """
    Return the extra dashboard context. ``leads`` (and ``contacts``) MUST be the user's authorised querysets.
    Follow-up numbers and lists combine Leads and Contacts using crm/followups.py, so they match the top stat
    cards and the Follow-ups page.
    """
    start, prev_start, prev_end, monthly = _ranges(period, today)
    created = Q(created_at__date__gte=start, created_at__date__lte=today)
    created_prev = Q(created_at__date__gte=prev_start, created_at__date__lte=prev_end)
    not_active = Q(status__in=ACTIVE_EXCLUDED)
    pending_fu = followups.actionable_q(Lead)

    # ---- one aggregate for every KPI / insight number ------------------------------------------
    agg = leads.order_by().aggregate(
        total=Count("id"),
        new_period=Count("id", filter=created),
        new_prev=Count("id", filter=created_prev),
        active=Count("id", filter=~not_active),
        approved=Count("id", filter=Q(status=Lead.STATUS_APPROVED)),
        rejected=Count("id", filter=Q(status=Lead.STATUS_REJECTED)),
        fu_today=Count("id", filter=pending_fu & Q(next_followup_date=today)),
        fu_overdue=Count("id", filter=pending_fu & Q(next_followup_date__lt=today)),
        fu_week=Count("id", filter=pending_fu & Q(next_followup_date__gt=today, next_followup_date__lte=today + timedelta(days=7))),
        untouched=Count("id", filter=Q(status=Lead.STATUS_NEW, last_contacted__isnull=True,
                                       created_at__date__lt=today - timedelta(days=1))),
        docs_pending=Count("id", filter=Q(status=Lead.STATUS_DOCS_PENDING)),
        approved_value=Sum("loan_amount", filter=Q(status=Lead.STATUS_APPROVED)),
        open_value=Sum("loan_amount", filter=~not_active),
    )
    total = agg["total"]
    approved_value = agg["approved_value"] or Decimal(0)
    open_value = agg["open_value"] or Decimal(0)

    # ---- pipeline: counts and loan value per stage, one query -----------------------------------
    stage_rows = {r["status"]: r for r in leads.order_by().values("status").annotate(n=Count("id"), amt=Sum("loan_amount"))}
    pipeline = []
    for code, label in Lead.STATUS_CHOICES:
        r = stage_rows.get(code, {})
        n = r.get("n", 0)
        pipeline.append({
            "code": code, "label": label, "count": n, "amount": r.get("amt") or Decimal(0),
            "pct": round(n * 100 / total, 1) if total else 0,
        })

    top_stage = max([p_["count"] for p_ in pipeline] or [0])
    for p_ in pipeline:
        p_["bar"] = round(p_["count"] * 100 / top_stage) if top_stage else 0

    # ---- trend: this period vs the previous one, one query over both ---------------------------
    if monthly:
        buckets = [_month_start(today, back) for back in range(11, -1, -1)]
        prev_buckets = [_month_start(today, back) for back in range(23, 11, -1)]
        qs = (leads.order_by().filter(created_at__date__gte=prev_start, created_at__date__lte=today)
              .annotate(b=TruncMonth("created_at")).values("b")
              .annotate(n=Count("id"), n_open=Count("id", filter=~not_active),
                        n_appr=Count("id", filter=Q(status=Lead.STATUS_APPROVED))))
        rows = [{"b": r["b"].date() if hasattr(r["b"], "date") else r["b"], "n": r["n"],
                 "n_open": r["n_open"], "n_appr": r["n_appr"]} for r in qs]
        labels = [b.strftime("%b %y") for b in buckets]
    else:
        buckets = [start + timedelta(days=i) for i in range(period["days"])]
        prev_buckets = [prev_start + timedelta(days=i) for i in range(period["days"])]
        qs = (leads.order_by().filter(created_at__date__gte=prev_start, created_at__date__lte=today)
              .annotate(b=TruncDate("created_at")).values("b")
              .annotate(n=Count("id"), n_open=Count("id", filter=~not_active),
                        n_appr=Count("id", filter=Q(status=Lead.STATUS_APPROVED))))
        rows = list(qs)
        labels = [f"{b.day} {b.strftime('%b')}" for b in buckets]
    trend_values = _bucket_series(rows, buckets)
    trend_prev = _bucket_series(rows, prev_buckets)
    open_values = _bucket_series(rows, buckets, "n_open")
    approved_values = _bucket_series(rows, buckets, "n_appr")

    # ---- lead sources for leads created in the period ------------------------------------------
    src_rows = (leads.order_by().filter(created)
                .values("source").annotate(n=Count("id")).order_by("-n"))
    merged = OrderedDict()
    for r in src_rows:
        name = (r["source"] or "").strip() or UNSPECIFIED_SOURCE
        merged[name] = merged.get(name, 0) + r["n"]
    ranked = sorted(merged.items(), key=lambda kv: -kv[1])
    top, rest = ranked[:5], ranked[5:]
    sources = [{"label": k, "count": v} for k, v in top]
    if rest:
        sources.append({"label": "Other", "count": sum(v for _, v in rest)})
    src_total = sum(s["count"] for s in sources)
    for s in sources:
        s["pct"] = round(s["count"] * 100 / src_total, 1) if src_total else 0

    # ---- follow-ups: Leads + Contacts, one eligibility rule -------------------------------------
    cfu = followups.counts(contacts, today) if contacts is not None else {"today": 0, "overdue": 0, "week": 0}
    fu_today = agg["fu_today"] + cfu["today"]
    fu_overdue = agg["fu_overdue"] + cfu["overdue"]
    fu_week = agg["fu_week"] + cfu["week"]
    upcoming = followups.merged_items(
        leads, contacts if contacts is not None else Contact.objects.none(), 5, user=user,
        next_followup_date__gt=today, next_followup_date__lte=today + timedelta(days=7),
    )

    # ---- sparkline for "Follow-ups due": the due backlog by its due date inside the period ------------
    # Only the CURRENT follow-up date of each record is stored, so history of "how many were due on day X" does not
    # exist. What is real, and what the card's number is made of, is: today's due items grouped by their due date.
    # Items that fell due before the period starts are not drawn (they still count in the number).
    fu_field = "next_followup_date"
    fu_buckets = buckets
    fu_rows = {}
    for qs in (leads, contacts if contacts is not None else Contact.objects.none()):
        rng = followups.actionable(qs).filter(next_followup_date__gte=start, next_followup_date__lte=today)
        grouped = (rng.order_by().annotate(b=TruncMonth(fu_field)).values("b") if monthly
                   else rng.order_by().values(b=F(fu_field))).annotate(n=Count("id"))
        for r in grouped:
            key = r["b"].date() if hasattr(r["b"], "date") else r["b"]
            fu_rows[key] = fu_rows.get(key, 0) + r["n"]
    fu_values = [fu_rows.get(b, 0) for b in fu_buckets]

    # ---- recent activity (timeline entries on leads this user may see) -------------------------
    activity_qs = Activity.objects.filter(lead__isnull=False)
    if not admin:
        activity_qs = activity_qs.filter(lead__in=leads.values("pk"))
    activity = list(activity_qs.select_related("lead").order_by("-created_at", "-id")[:7])

    # ---- calls today (real synced call records) ------------------------------------------------
    calls_qs = CallRecord.objects.filter(started_at__date=today)
    if not admin:
        calls_qs = calls_qs.filter(staff=user)
    calls_today = calls_qs.count()

    # ---- team performance (admin only): all-time leads per assignee ----------------------------
    team = []
    if admin:
        rows = list(
            leads.order_by().exclude(assigned_to=None).values("assigned_to")
            .annotate(n=Count("id"), approved=Count("id", filter=Q(status=Lead.STATUS_APPROVED)),
                      active=Count("id", filter=~not_active))
            .order_by("-approved", "-n")[:5]
        )
        names = {u.pk: user_label(u) for u in org_users().filter(pk__in=[r["assigned_to"] for r in rows])}
        top_n = max([r["n"] for r in rows] or [1])
        for r in rows:
            team.append({
                "name": names.get(r["assigned_to"], "—"), "leads": r["n"], "approved": r["approved"], "active": r["active"],
                "rate": round(r["approved"] * 100 / r["n"]) if r["n"] else 0, "bar": round(r["n"] * 100 / top_n),
            })

    # ---- rule-based insights: every line is a count of real rows with a link to those rows -----
    insights = []
    if fu_overdue:
        insights.append({"tone": "danger", "icon": "calendar-clock", "title": f"{fu_overdue} overdue follow-up{'s' if fu_overdue != 1 else ''}",
                         "text": "Scheduled follow-ups past their date (leads and contacts).", "qs": "followup=overdue", "url": "followups", "cta": "Review"})
    if agg["untouched"]:
        insights.append({"tone": "warning", "icon": "phone-call", "title": f"{agg['untouched']} new lead{'s' if agg['untouched'] != 1 else ''} not contacted",
                         "text": "Created over a day ago and never contacted.", "qs": "status=new", "cta": "Open"})
    if agg["docs_pending"]:
        insights.append({"tone": "info", "icon": "file-text", "title": f"{agg['docs_pending']} lead{'s' if agg['docs_pending'] != 1 else ''} waiting on documents",
                         "text": "Status is Documents Pending.", "qs": "status=docs_pending", "cta": "Open"})
    if sources and src_total and sources[0]["label"] not in (UNSPECIFIED_SOURCE, "Other"):
        insights.append({"tone": "success", "icon": "trending-up", "title": f"{sources[0]['label']} is your top source",
                         "text": f"{sources[0]['pct']:g}% of leads in the {period['label'].lower()}.", "qs": "source=" + sources[0]["label"], "cta": "View"})
    if fu_week:
        insights.append({"tone": "info", "icon": "calendar-days", "title": f"{fu_week} follow-up{'s' if fu_week != 1 else ''} in the next 7 days",
                         "text": "Already scheduled.", "qs": "followup=upcoming", "url": "followups", "cta": "View"})
    # The "Needs your attention" panel lists what is NOT already shown elsewhere on the page: follow-ups have their own
    # card, and "top source" is an observation (the Lead sources chart), not something that needs action.
    attention = [i for i in insights if i.get("url") != "followups" and i["tone"] != "success"][:4]
    insights = insights[:4]

    # ---- KPI cards -----------------------------------------------------------------------------
    delta = _pct_change(agg["new_period"], agg["new_prev"])
    approval_rate = round(agg["approved"] * 100 / total, 1) if total else 0
    due = fu_today + fu_overdue
    unit = "month" if monthly else "day"
    win = period["label"].lower()
    delta_text = f"vs previous {period['label'].lower().replace('last ', '')}" if delta is not None else ""

    def kpi_spark(values, caption):
        parts = spark_parts(values)
        parts["caption"] = caption if not parts["empty"] else f"No data in the {win}"
        parts["note"] = "The last point is the current month so far." if monthly else ""
        return parts

    kpis = [
        {"key": "total", "label": "Total leads" if admin else "My leads", "value": total, "icon": "users", "tone": "blue",
         "delta": delta, "delta_text": delta_text,
         "sub": f"{agg['new_period']} new in the {win}", "qs": "",
         "sp": kpi_spark(trend_values, f"New leads per {unit}")},
        {"key": "active", "label": "Active leads", "value": agg["active"], "icon": "funnel", "tone": "indigo",
         "sub": f"{round(agg['active'] * 100 / total)}% of all leads are still open" if total else "No leads yet", "qs": "status=active",
         "sp": kpi_spark(open_values, f"New leads per {unit} that are still open")},
        {"key": "approved", "label": "Approved", "value": agg["approved"], "icon": "badge-check", "tone": "green",
         "sub": f"{approval_rate:g}% approval rate" if total else "No leads yet", "qs": "status=approved",
         "sp": kpi_spark(approved_values, f"New leads per {unit} now approved")},
        {"key": "followups", "label": "Follow-ups due", "value": due, "icon": "calendar-clock",
         "tone": "red" if fu_overdue else "amber",
         "sub": (f"{fu_overdue} overdue · {fu_today} today" if due else "Nothing due today"), "url": "followups",
         "sp": kpi_spark(fu_values, f"Due follow-ups by due {unit}")},
    ]
    for k in kpis:  # `spark` (points string) stays available for anything that already reads it
        k["spark"] = k["sp"]["points"] if not k["sp"]["empty"] else ""

    # ---- operations snapshot: the remaining original counts, kept so no number disappears ------
    keep = ("Total Contacts", "My Contacts", "Documents Pending", "Documents Complete", "Transferred", "Transferred by me",
            "Total Staff", "Imported Batches")
    snapshot = [s for s in base_stats if s["label"] in keep]
    snapshot.append({"label": "Calls today", "value": calls_today})

    return {
        "period": period,
        "periods": [{"key": k, "label": v[1], "short": v[2]} for k, v in PERIODS.items()],
        "kpis": kpis,
        "pipeline": pipeline,
        "pipeline_total": total,
        "approval_rate": approval_rate,
        "approved_value": approved_value,
        "open_value": open_value,
        "has_loan_values": bool(approved_value or open_value),
        "sources": sources,
        "sources_total": src_total,
        "upcoming_followups": upcoming,
        "recent_activity": activity,
        "team": team,
        "insights": insights,
        "attention": attention,
        "snapshot": snapshot,
        "new_in_period": agg["new_period"],
        "chart_data": {
            "trend": {"labels": labels, "values": trend_values, "previous": trend_prev,
                      "total": sum(trend_values), "previous_total": sum(trend_prev), "monthly": monthly,
                      "periodLabel": period["label"]},
            "sources": {"labels": [s["label"] for s in sources], "values": [s["count"] for s in sources]},
        },
    }
