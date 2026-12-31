"""Tie synced CallRecords to the CallAttempt that started them (same staff, same number, shortly before the call began)."""
import datetime

from crm.models import CallAttempt, CallInsight, CallRecord

WINDOW_BEFORE = datetime.timedelta(minutes=15)   # the attempt is recorded when the dialer opens, i.e. before the log entry's start
WINDOW_AFTER = datetime.timedelta(minutes=2)


def link_records(staff_id, external_ids):
    """Returns the number of calls linked. One query for the calls, one for the candidate attempts, bulk writes."""
    calls = list(CallRecord.objects.filter(staff_id=staff_id, external_call_id__in=external_ids, attempts__isnull=True))
    if not calls:
        return 0
    phones = {c.phone_normalized for c in calls if c.phone_normalized}
    lo = min(c.started_at for c in calls) - WINDOW_BEFORE
    hi = max(c.started_at for c in calls) + WINDOW_AFTER
    pool = list(CallAttempt.objects.filter(
        staff_id=staff_id, phone_normalized__in=phones, call_record__isnull=True, initiated_at__gte=lo, initiated_at__lte=hi,
        channel__in=[CallAttempt.CHANNEL_CALL, CallAttempt.CHANNEL_NATIVE]).order_by("initiated_at", "id"))
    used, to_update_calls, to_update_attempts = set(), [], []
    for call in sorted(calls, key=lambda c: c.started_at):
        best = None
        for a in pool:
            if a.pk in used or a.phone_normalized != call.phone_normalized:
                continue
            gap = (call.started_at - a.initiated_at)
            if -WINDOW_AFTER <= gap <= WINDOW_BEFORE and (best is None or abs(gap) < abs(call.started_at - best.initiated_at)):
                best = a
        if best is None:
            continue
        used.add(best.pk)
        best.call_record_id, best.status = call.pk, CallAttempt.STATUS_LINKED
        to_update_attempts.append(best)
        if best.followup_purpose or best.followup_due_date:
            to_update_calls.append((call, best))
    if to_update_attempts:
        CallAttempt.objects.bulk_update(to_update_attempts, ["call_record", "status"])
    if to_update_calls:
        # snapshot into the side table; create-only (ignore_conflicts), so a re-run never overwrites what is already there
        CallInsight.objects.bulk_create(
            [CallInsight(call=c, followup_due_date=a.followup_due_date, followup_due_time=a.followup_due_time,
                         followup_purpose=a.followup_purpose) for c, a in to_update_calls], ignore_conflicts=True)
    return len(to_update_attempts)
