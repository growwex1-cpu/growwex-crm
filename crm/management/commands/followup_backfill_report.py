"""
READ-ONLY report: records that carry a follow-up date but a blank follow-up status.

    python manage.py followup_backfill_report            # human-readable
    python manage.py followup_backfill_report --json     # machine-readable

These are the rows a future backfill ("blank status + date => pending") would touch. This command only runs
SELECT / aggregate queries: it never saves, updates or deletes anything, so it is safe to run against
production. It answers, per model and per status:

  * how many records are affected,
  * how many of those are ELIGIBLE (not Not-Interested / rejected) and so would actually enter the
    actionable queue, split into overdue / due today / upcoming,
  * how many are terminal and would stay out of the queue,

plus how many records that are *already* pending would leave the queue because of the terminal-status rule.
"""
import json
from collections import OrderedDict

from django.core.management.base import BaseCommand
from django.db.models import Count, Q
from django.utils import timezone

from crm import followups
from crm.models import Contact, Lead
from tenancy.commands import per_organization


def _split(qs, today, model):
    """overdue / today / upcoming + eligible/terminal counts for a queryset of blank-status dated rows."""
    terminal = followups.terminal_q(model)
    eligible = ~terminal
    return qs.order_by().aggregate(
        affected=Count("id"),
        eligible=Count("id", filter=eligible),
        terminal=Count("id", filter=terminal),
        would_be_overdue=Count("id", filter=eligible & Q(next_followup_date__lt=today)),
        would_be_today=Count("id", filter=eligible & Q(next_followup_date=today)),
        would_be_upcoming=Count("id", filter=eligible & Q(next_followup_date__gt=today)),
    )


def build_report(today=None):
    today = today or timezone.localdate()
    report = OrderedDict(as_of=today.isoformat())

    lead_blank = Lead.objects.filter(next_followup_date__isnull=False, followup_status="")
    contact_blank = Contact.objects.filter(next_followup_date__isnull=False, followup_status="", is_deleted=False)

    for label, model, blank, status_field in (
        ("leads", Lead, lead_blank, "status"),
        ("contacts", Contact, contact_blank, "status"),
    ):
        section = OrderedDict(total_affected=blank.count(), totals=_split(blank, today, model))
        by_status = OrderedDict()
        for row in blank.order_by().values(status_field).annotate(n=Count("id")).order_by(status_field):
            by_status[row[status_field]] = _split(blank.filter(**{status_field: row[status_field]}), today, model)
        section["by_status"] = by_status
        if model is Lead:
            by_interest = OrderedDict()
            for row in blank.order_by().values("interest").annotate(n=Count("id")).order_by("interest"):
                by_interest[row["interest"] or "(blank)"] = row["n"]
            section["by_interest"] = by_interest
        # Context: today's stored follow-up statuses, and already-pending rows the terminal rule removes.
        base = model.objects.all() if model is Lead else model.objects.filter(is_deleted=False)
        section["stored_followup_status"] = {
            (r["followup_status"] or "(blank)"): r["n"]
            for r in base.order_by().values("followup_status").annotate(n=Count("id"))
        }
        section["pending_rows_leaving_queue_because_terminal"] = base.filter(
            followup_status=followups.PENDING, next_followup_date__isnull=False
        ).filter(followups.terminal_q(model)).count()
        report[label] = section
    return report


@per_organization
class Command(BaseCommand):
    help = "Read-only report of records with a follow-up date but blank follow-up status. Changes nothing."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="Print JSON instead of text.")

    def handle(self, *args, **opts):
        report = build_report()
        if opts["json"]:
            self.stdout.write(json.dumps(report, indent=2, default=str))
            return
        w = self.stdout.write
        w(f"Follow-up backfill report (READ-ONLY) as of {report['as_of']}")
        for label in ("leads", "contacts"):
            s = report[label]
            t = s["totals"]
            w(f"\n== {label.upper()} with a follow-up date but blank status: {s['total_affected']}")
            w(f"   eligible (would become actionable): {t['eligible']}  "
              f"[overdue {t['would_be_overdue']} / today {t['would_be_today']} / upcoming {t['would_be_upcoming']}]")
            w(f"   terminal (Not Interested / rejected; would stay out of queues): {t['terminal']}")
            w("   by status:")
            for status, r in s["by_status"].items():
                w(f"     {status or '(blank)':<22} affected {r['affected']:<6} eligible {r['eligible']:<6} "
                  f"overdue {r['would_be_overdue']:<6} today {r['would_be_today']:<6} upcoming {r['would_be_upcoming']:<6}")
            if "by_interest" in s:
                w("   by interest: " + ", ".join(f"{k}={v}" for k, v in s["by_interest"].items()))
            w("   stored followup_status today: " + ", ".join(f"{k}={v}" for k, v in s["stored_followup_status"].items()))
            w(f"   already-pending rows that leave the queue (terminal rule): {s['pending_rows_leaving_queue_because_terminal']}")
        w("\nNothing was modified.")
