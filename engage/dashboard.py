"""
Engage AI dashboard (Phase 02): data layer.

HONESTY RULES
* Only data that really exists is shown. In this codebase that is the CRM's contacts and audience segments.
  There are NO WhatsApp, email, campaign, workflow or automation tables yet, so those KPIs, charts and events render
  as "Coming soon" (module not built) or "Not connected" (module marked available but nothing registered). Never zero,
  never a made-up number.
* No dashboard models were created. Contacts come from crm.access.visible_contacts(), the SAME function the CRM contacts
  list uses, so reference-based and assignment-based visibility is inherited unchanged.
* Percentage changes are shown only when the previous equal-length period has data (previous > 0).

EXTENDING (later phases): register a provider instead of editing the dashboard:
    from engage import dashboard
    dashboard.register_kpi_provider("whatsapp_total", fn)      # fn(user, rng) -> KpiValue(value, previous)
    dashboard.register_chart_provider("whatsapp_activity", fn) # fn(user, rng) -> list[int], one per rng.buckets
    dashboard.register_activity_provider(fn)                   # fn(user, limit) -> list[ActivityItem]
A provider that raises is caught and shown as "Unavailable"; it can never take the page down.
"""
import datetime
import logging
from dataclasses import dataclass
from typing import Callable, List, Optional

from django.db.models import Count, Exists, OuterRef, Q
from django.db.models.functions import ExtractHour, TruncDate
from django.urls import reverse
from django.utils import timezone

from crm import access
from crm.models import ContactSegment, Segment

from . import navigation as nav

log = logging.getLogger(__name__)

MAX_CUSTOM_DAYS = 92
ACTIVITY_LIMIT = 10
PRESETS = (("today", "Today", 1), ("7d", "Last 7 days", 7), ("30d", "Last 30 days", 30))


# ------------------------------------------------------------------ date range
@dataclass(frozen=True)
class DateRange:
    key: str            # today | 7d | 30d | custom
    label: str
    start: datetime.date
    end: datetime.date  # inclusive
    notice: str = ""

    @property
    def days(self):
        return (self.end - self.start).days + 1

    @property
    def hourly(self):
        return self.days == 1

    @staticmethod
    def _aware(d):
        return timezone.make_aware(datetime.datetime.combine(d, datetime.time.min))

    @property
    def start_dt(self):
        return self._aware(self.start)

    @property
    def end_dt(self):  # exclusive
        return self._aware(self.end + datetime.timedelta(days=1))

    @property
    def prev_start_dt(self):
        return self._aware(self.start - datetime.timedelta(days=self.days))

    @property
    def buckets(self):
        """One bucket per hour (single day) or per day."""
        if self.hourly:
            return list(range(24))
        return [self.start + datetime.timedelta(days=i) for i in range(self.days)]

    @property
    def bucket_labels(self):
        if self.hourly:
            return [f"{h:02d}:00" for h in range(24)]
        return [d.strftime("%d %b") for d in self.buckets]

    @property
    def compare_label(self):
        return "vs previous day" if self.days == 1 else f"vs previous {self.days} days"


def resolve_range(params, today=None):
    """GET params -> DateRange. Never raises: bad input falls back to the last 7 days with an explanatory notice."""
    today = today or timezone.localdate()
    key = (params.get("range") or "7d").strip()
    for k, label, days in PRESETS:
        if key == k:
            return DateRange(k, label, today - datetime.timedelta(days=days - 1), today)
    fallback = DateRange("7d", "Last 7 days", today - datetime.timedelta(days=6), today)
    if key != "custom":
        return fallback
    try:
        start = datetime.date.fromisoformat((params.get("start") or "").strip())
        end = datetime.date.fromisoformat((params.get("end") or "").strip())
    except ValueError:
        return DateRange(**{**fallback.__dict__, "notice": "That date range was not valid, so the last 7 days are shown."})
    notice = ""
    if start > end:
        start, end = end, start
        notice = "The start and end dates were swapped."
    if start > today:
        return DateRange(**{**fallback.__dict__, "notice": "Custom ranges cannot start in the future, so the last 7 days are shown."})
    if end > today:
        end, notice = today, "The end date was moved back to today."
    if (end - start).days + 1 > MAX_CUSTOM_DAYS:
        start, notice = end - datetime.timedelta(days=MAX_CUSTOM_DAYS - 1), f"Custom ranges are limited to {MAX_CUSTOM_DAYS} days; showing the most recent {MAX_CUSTOM_DAYS}."
    return DateRange("custom", f"{start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}", start, end, notice)


# -------------------------------------------------------------------- providers
@dataclass(frozen=True)
class KpiValue:
    value: int
    previous: Optional[int] = None   # same metric for the previous equal-length period; None = unknown
    note: str = ""


class NotConnected(Exception):
    """Raised by a provider whose integration is not configured. Shown as 'Not connected' with the exception text."""


class Restricted(Exception):
    """Raised by a provider when this user may not see its data. Shown as 'Restricted'; no numbers are exposed."""


@dataclass(frozen=True)
class ActivityItem:
    when: datetime.datetime
    description: str
    status: str = ""
    tone: str = "plain"              # success | info | warning | danger | plain
    actor: str = ""
    icon: str = "activity"


KPI_PROVIDERS: dict = {}
CHART_PROVIDERS: dict = {}
ACTIVITY_PROVIDERS: List[Callable] = []


def register_kpi_provider(key, fn):
    KPI_PROVIDERS[key] = fn


def register_chart_provider(key, fn):
    CHART_PROVIDERS[key] = fn


def register_activity_provider(fn):
    ACTIVITY_PROVIDERS.append(fn)


# (key, label, icon, module that will own the data)
KPI_DEFS = (
    ("whatsapp_total", "Total WhatsApp messages", "message-square", "whatsapp-cloud-api"),
    ("whatsapp_sent", "WhatsApp sent", "message-square", "whatsapp-cloud-api"),
    ("whatsapp_delivered", "WhatsApp delivered", "circle-check", "whatsapp-cloud-api"),
    ("whatsapp_failed", "WhatsApp failed", "circle-alert", "whatsapp-cloud-api"),
    ("email_campaigns", "Email campaigns", "mail", "email-campaigns"),
    ("emails_sent", "Emails sent", "mail", "email-campaigns"),
    ("contacts", "Contacts & audience", "contact-round", None),          # live: CRM contacts
    ("workflows_active", "Active workflows", "zap", "workflow-builder"),
    ("automation_pending", "Pending automation tasks", "clock", "workflow-builder"),
)
CHART_DEFS = (
    ("audience", "Audience growth", "New contacts added", "contact-round", None),     # live
    ("whatsapp_activity", "WhatsApp message activity", "Messages over time", "message-square", "whatsapp-cloud-api"),
    ("email_activity", "Email activity", "Emails over time", "mail", "email-campaigns"),
    ("delivery_vs_failure", "Delivery vs failure", "Delivered and failed messages", "circle-check", "whatsapp-cloud-api"),
    ("campaign_performance", "Campaign performance", "Results by campaign", "target", "whatsapp-campaigns"),
    ("workflow_activity", "Workflow execution activity", "Runs over time", "shuffle", "workflow-builder"),
)
_NOT_BUILT = {
    "whatsapp-cloud-api": "WhatsApp is not connected yet.",
    "whatsapp-campaigns": "WhatsApp is not connected yet.",
    "email-campaigns": "Email marketing is not connected yet.",
    "workflow-builder": "Workflows are not connected yet.",
}


def _unbuilt_state(module_key):
    return "coming_soon" if nav.MODULES[module_key].status == nav.PLANNED else "not_connected"


def _fmt(n):
    return f"{int(n):,}"


def _delta(value, previous, rng):
    if previous is None or previous <= 0:
        return None
    pct = round(100 * (value - previous) / previous)
    direction = "up" if pct > 0 else "down" if pct < 0 else "flat"
    sign = "+" if pct > 0 else ""
    return {"pct": pct, "dir": direction, "text": f"{sign}{pct}% {rng.compare_label}"}


# ------------------------------------------------------------- real data: contacts
def can_view_contacts(user):
    return access.is_admin(user) or access.has_perm(user, "contacts_view") or access.has_perm(user, "contacts_view_all")


def can_view_segments(user):
    return access.can_manage_segments(user) or can_view_contacts(user)


def visible_segments(user):
    """
    Segments this person may see on the dashboard (names, counts, creators, events).
    * Segment managers (admin or segments_manage): every segment, exactly like the CRM segment list for them.
    * Everyone else with contact access: only segments that contain at least one contact THEY can see
      (crm.access.visible_contacts). This is deliberately STRICTER than the CRM segment list, which shows every segment
      name to staff and only scopes the member counts; the dashboard does not reveal segments a person has no
      contact in. Relax it here, in one place, if you prefer the CRM list behaviour.
    * No contact access and not a manager: nothing.
    """
    if access.can_manage_segments(user):
        return Segment.objects.all()
    if not can_view_contacts(user):
        return Segment.objects.none()
    mine = ContactSegment.objects.filter(segment=OuterRef("pk"), contact__in=access.visible_contacts(user).values("pk"))
    return Segment.objects.filter(Exists(mine))


def bucketed_counts(qs, field, rng):
    """Rows per hour (single day) or per day inside the range, zero-filled, in one grouped query. Reusable by providers."""
    window = qs.filter(**{f"{field}__gte": rng.start_dt, f"{field}__lt": rng.end_dt})
    extract = ExtractHour(field) if rng.hourly else TruncDate(field)
    rows = window.annotate(b=extract).values("b").annotate(n=Count("pk")).order_by("b")
    per_bucket = {r["b"]: r["n"] for r in rows}
    return [per_bucket.get(b, 0) for b in rng.buckets]


def contacts_summary(user, rng):
    """Everything the dashboard needs from contacts in 3 queries, however many contacts exist. None = not allowed."""
    if not can_view_contacts(user):
        return None
    qs = access.visible_contacts(user)
    in_range = Q(created_at__gte=rng.start_dt, created_at__lt=rng.end_dt)
    agg = qs.aggregate(
        total=Count("pk"),
        added=Count("pk", filter=in_range),
        previous=Count("pk", filter=Q(created_at__gte=rng.prev_start_dt, created_at__lt=rng.start_dt)),
    )
    series = bucketed_counts(qs, "created_at", rng)
    return {**agg, "series": series, "segments": visible_segments(user).filter(is_active=True).count()}


# ---------------------------------------------------------------------- charts
def build_bar_chart(values, labels):
    """Server-side SVG geometry. Labels live in HTML (so they stay readable on a 320px screen); rects are scaled."""
    n = len(values)
    peak = max(values) if values else 0
    top = _nice_max(peak)
    bars = []
    for i, v in enumerate(values):
        h = 0 if top == 0 else round(100 * v / top, 2)
        if v > 0:
            h = max(h, 1.5)
        bars.append({"x": i * 10 + 1, "w": 8, "h": h, "y": round(100 - h, 2), "title": f"{labels[i]}: {_fmt(v)}"})
    return {"bars": bars, "vb_width": max(n, 1) * 10, "peak": peak, "top": top, "total": sum(values),
            "first": labels[0] if labels else "", "last": labels[-1] if labels else "",
            "rows": [{"label": labels[i], "value": values[i]} for i in range(n)]}


def _nice_max(peak):
    if peak <= 0:
        return 0
    for step in (1, 2, 4, 5, 10):
        if peak <= step:
            return step
    magnitude = 10 ** (len(str(int(peak))) - 1)
    for m in (1, 2, 2.5, 5, 10):
        if peak <= m * magnitude:
            return int(m * magnitude)
    return int(peak)


# -------------------------------------------------------------------- activity
def _segment_activity(user, limit):
    """Audience events that really exist: segments created (Segment.created_at / created_by), scoped per visible_segments().
    The creator's name is shown only to segment managers."""
    if not can_view_segments(user):
        return []
    manager = access.can_manage_segments(user)
    items = []
    for s in visible_segments(user).select_related("created_by").order_by("-created_at")[:limit]:
        actor = ""
        if manager and s.created_by:
            actor = s.created_by.get_full_name() or s.created_by.get_username()
        items.append(ActivityItem(
            when=s.created_at, description=f"Audience segment \u201c{s.name}\u201d created",
            status="Active" if s.is_active else "Inactive", tone="success" if s.is_active else "plain",
            actor=actor, icon="layers"))
    return items


def recent_activity(user, limit=ACTIVITY_LIMIT):
    items, failed = [], False
    for fn in [_segment_activity, *ACTIVITY_PROVIDERS]:
        try:
            got = list(fn(user, limit))
            for i in got:
                if not isinstance(i, ActivityItem) or not isinstance(i.when, datetime.datetime) or timezone.is_naive(i.when):
                    raise TypeError(f"invalid activity item from {fn!r}: {i!r}")
            items.extend(got)
        except Exception:  # a broken integration must not break the dashboard
            log.exception("Engage activity provider failed: %r", fn)
            failed = True
    items.sort(key=lambda i: i.when, reverse=True)
    rows = [{"description": i.description, "status": i.status, "tone": i.tone, "actor": i.actor, "icon": i.icon,
             "when_label": timezone.localtime(i.when).strftime("%d %b %Y, %H:%M")} for i in items[:limit]]
    return rows, failed


def _valid_series(values, rng):
    return (isinstance(values, (list, tuple)) and len(values) == len(rng.buckets)
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in values))


# ------------------------------------------------------------------- assembly
def _kpis(user, rng, contacts):
    out = []
    for key, label, icon, module_key in KPI_DEFS:
        card = {"key": key, "label": label, "icon": icon, "state": "live", "value": "", "note": "", "delta": None}
        if key == "contacts":
            if contacts is None:
                card.update(state="restricted", value="\u2014", note="Needs access to contacts in the CRM.")
            else:
                card.update(value=_fmt(contacts["total"]),
                            note=f"{_fmt(contacts['added'])} added in range \u00b7 {_fmt(contacts['segments'])} active segments",
                            delta=_delta(contacts["added"], contacts["previous"], rng))
        elif key in KPI_PROVIDERS:
            try:
                kv = KPI_PROVIDERS[key](user, rng)
                card.update(value=_fmt(kv.value), note=kv.note or "In the selected range", delta=_delta(kv.value, kv.previous, rng))
            except NotConnected as e:
                card.update(state="not_connected", value="\u2014", note=str(e))
            except Restricted as e:
                card.update(state="restricted", value="\u2014", note=str(e))
            except Exception:
                log.exception("Engage KPI provider failed: %s", key)
                card.update(state="error", value="\u2014", note="Temporarily unavailable.")
        else:
            card.update(state=_unbuilt_state(module_key), value="\u2014", note=_NOT_BUILT[module_key])
        out.append(card)
    return out


def _charts(user, rng, contacts):
    out = []
    for key, title, subtitle, icon, module_key in CHART_DEFS:
        ch = {"key": key, "title": title, "subtitle": subtitle, "icon": icon, "state": "live", "chart": None, "message": ""}
        values = None
        if key == "audience":
            if contacts is None:
                ch.update(state="restricted", message="Needs access to contacts in the CRM.")
            else:
                values = contacts["series"]
        elif key in CHART_PROVIDERS:
            try:
                values = CHART_PROVIDERS[key](user, rng)
            except NotConnected as e:
                ch.update(state="not_connected", message=str(e))
            except Restricted as e:
                ch.update(state="restricted", message=str(e))
            except Exception:
                log.exception("Engage chart provider failed: %s", key)
                ch.update(state="error", message="Temporarily unavailable.")
        else:
            ch.update(state=_unbuilt_state(module_key), message=_NOT_BUILT[module_key])
        if values is not None:
            if not _valid_series(values, rng):   # a provider returning the wrong shape must not take the page down
                log.error("Engage chart provider returned an invalid series: %s", key)
                ch.update(state="error", message="Temporarily unavailable.")
            else:
                ch["chart"] = build_bar_chart([int(v) for v in values], rng.bucket_labels)
                if ch["chart"]["total"] == 0:
                    ch["message"] = "No activity in this range."
        out.append(ch)
    return out


def _quick_actions(user):
    manage = user.has_perm(f"crm.{nav.MANAGE_PERM}")
    def planned(label, icon, module_key):
        m = nav.MODULES[module_key]
        if not nav.can_see(user, m):
            return {"label": label, "icon": icon, "state": "restricted", "url": ""}
        return {"label": label, "icon": icon, "state": "coming_soon" if m.status == nav.PLANNED else "available",
                "url": "" if m.status == nav.PLANNED else nav.module_url(m)}
    contacts_ok = can_view_contacts(user)
    return [
        planned("Create WhatsApp campaign", "message-square", "whatsapp-campaigns"),
        planned("Create email campaign", "mail", "email-campaigns"),
        planned("Open unified inbox", "inbox", "whatsapp-inbox"),
        planned("Create workflow", "shuffle", "workflow-builder"),
        {"label": "Manage contacts (CRM)", "icon": "contact-round", "state": "available" if contacts_ok else "restricted",
         "url": reverse("contacts") if contacts_ok else ""},
        planned("Open integrations", "link", "integrations"),
        planned("View analytics", "chart-line", "analytics"),
    ]


def _module_overview(user):
    sections = []
    for s in nav.SECTIONS:
        mods = []
        for m in s.modules:
            if not nav.can_see(user, m):
                state, url = "restricted", ""
            elif m.status == nav.AVAILABLE:
                state, url = "available", nav.module_url(m)
            else:
                state, url = "coming_soon", nav.module_url(m)
            mods.append({"label": m.label, "summary": m.summary, "icon": m.icon, "state": state, "url": url})
        sections.append({"label": s.label, "icon": s.icon, "modules": mods})
    return sections


def greeting(user, now=None):
    now = timezone.localtime(now or timezone.now())
    part = "morning" if now.hour < 12 else "afternoon" if now.hour < 17 else "evening"
    name = (user.first_name or user.get_username()).strip()
    return f"Good {part}, {name}"


def build_dashboard(user, params, now=None):
    rng = resolve_range(params, today=timezone.localdate(now) if now else None)
    contacts = contacts_summary(user, rng)
    activity, activity_failed = recent_activity(user)
    return {
        "greeting": greeting(user, now),
        "today_label": (now and timezone.localtime(now) or timezone.localtime()).strftime("%A, %d %B %Y"),
        "range": rng,
        "presets": [{"key": k, "label": l, "active": rng.key == k} for k, l, _ in PRESETS],
        "custom_active": rng.key == "custom",
        "kpis": _kpis(user, rng, contacts),
        "charts": _charts(user, rng, contacts),
        "activity": activity, "activity_failed": activity_failed,
        "activity_restricted": not can_view_segments(user) and not ACTIVITY_PROVIDERS,
        "quick_actions": _quick_actions(user),
        "module_sections": _module_overview(user),
    }
