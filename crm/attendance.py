"""
Server-side staff attendance: the ONLY place attendance state changes.

Everything here derives user, date and times from the authenticated user and
the server clock. Nothing (user id, date, time, duration, status) is ever
accepted from the browser.
"""
import datetime
from dataclasses import dataclass
from typing import Optional
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from . import holidays as holiday_rules, settings_store
from .access import is_admin
from .models import Attendance, LunchBreak

STATE_NOT_STARTED = "not_started"
STATE_ACTIVE = "active"
STATE_ENDED = "ended"


class AttendanceError(Exception):
    """Base: a rejected transition. `message` is safe to show to the user."""

    message = "Attendance action not allowed."

    def __init__(self, message=None):
        super().__init__(message or self.message)
        self.message = message or self.message


class AlreadyStarted(AttendanceError):
    message = "Your day has already started."


class AlreadyEnded(AttendanceError):
    message = "Your day has already ended."


class NotStarted(AttendanceError):
    message = "You haven't started your day yet."


class PreviousDayOpen(AttendanceError):
    message = "Your previous day is still open. End it (or ask an admin to correct it) before starting a new day."


class OutsideWorkingHours(AttendanceError):
    message = "Working hours are over for today, so the day can't be started."


class HolidayBlocked(AttendanceError):
    """Start Day refused because today is an ACTIVE company holiday."""

    message = "Today is a holiday. Attendance can't be started."

    def __init__(self, holiday=None):
        self.holiday = holiday
        if holiday is None:
            super().__init__()
        else:
            super().__init__(f"Today is a holiday: {holiday.name} ({holiday_label(holiday)}). Attendance can't be started.")


# ------------------------------------------------------------------ config
def _now():
    """Single clock for the whole module (tests patch this)."""
    return timezone.now()


def business_tz():
    return ZoneInfo(settings.ATTENDANCE_TIMEZONE)


def _parse_hhmm(value):
    hh, mm = str(value).split(":")
    return datetime.time(int(hh), int(mm))


@dataclass(frozen=True)
class WorkingHours:
    """
    The EFFECTIVE working-hours configuration right now: an admin-saved value (Settings -> Working Hours) when one
    exists, otherwise the deployment default from settings.py / environment variables. Never cached across
    requests, so an admin edit applies to the very next request, job run and page render.
    """

    start: datetime.time
    end: datetime.time
    lunch_minutes: int
    working_days: Optional[frozenset]    # weekday numbers (Mon=0..Sun=6); None = legacy single weekly-off weekday
    auto_lunch_end: bool
    auto_end_day: bool
    deduct_lunch: bool
    full_day_min_minutes: int
    half_day_min_minutes: int


def _on(value, default=True):
    value = str(value if value is not None else "").strip().lower()
    return default if value == "" else value in ("1", "true", "yes", "on")


def _int_or(value, default, lo=0, hi=24 * 60):
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return n if lo <= n <= hi else default


def parse_working_days(raw):
    """'0,1,2,3,4,5' -> frozenset({0..5}); blank / invalid -> None (use the legacy weekly-off weekday)."""
    try:
        days = frozenset(int(x) for x in str(raw or "").replace(" ", "").split(",") if x != "")
    except ValueError:
        return None
    return days if days and all(0 <= d <= 6 for d in days) else None


def working_hours():
    stored = settings_store.get_group("wh_")

    def hhmm(key, fallback):
        try:
            return _parse_hhmm(stored[key]) if stored.get(key, "").strip() else _parse_hhmm(fallback)
        except (ValueError, TypeError):
            return _parse_hhmm(fallback)

    return WorkingHours(
        start=hhmm("wh_start", settings.ATTENDANCE_WORK_START),
        end=hhmm("wh_end", settings.ATTENDANCE_WORK_END),
        lunch_minutes=_int_or(stored.get("wh_lunch_minutes"), settings.ACTIVITY_LUNCH_MAX_MINUTES, lo=1),
        working_days=parse_working_days(stored.get("wh_working_days")),
        auto_lunch_end=_on(stored.get("wh_auto_lunch_end")),
        auto_end_day=_on(stored.get("wh_auto_end_day")),
        deduct_lunch=_on(stored.get("wh_deduct_lunch")),
        full_day_min_minutes=_int_or(stored.get("wh_full_day_min_minutes"), settings.ATTENDANCE_FULL_DAY_MIN_MINUTES, lo=1),
        half_day_min_minutes=_int_or(stored.get("wh_half_day_min_minutes"), settings.ATTENDANCE_HALF_DAY_MIN_MINUTES, lo=1),
    )


def work_start_at(work_date, wh=None):
    return datetime.datetime.combine(work_date, (wh or working_hours()).start, tzinfo=business_tz())


def work_end_at(work_date, wh=None):
    return datetime.datetime.combine(work_date, (wh or working_hours()).end, tzinfo=business_tz())


def business_date(now=None):
    return (now or _now()).astimezone(business_tz()).date()


def compute_status(duration):
    """
    Stored status of a FINISHED day, from actual worked time only (the one place thresholds are applied).
    full_day -> PRESENT, half_day -> HALF DAY, short_day -> ABSENT (see display_status()).
    """
    wh = working_hours()
    minutes = duration.total_seconds() / 60
    if minutes >= wh.full_day_min_minutes:
        return Attendance.STATUS_FULL_DAY
    if minutes >= wh.half_day_min_minutes:
        return Attendance.STATUS_HALF_DAY
    return Attendance.STATUS_SHORT_DAY


# ------------------------------------------------------------------ the five display statuses
PRESENT = "PRESENT"
HALF_DAY = "HALF DAY"
ABSENT = "ABSENT"
SUNDAY = "SUNDAY"
WEEKLY_OFF = "WEEKLY OFF"   # a weekly off that is not a Sunday (admin chose other non-working days)
HOLIDAY = "HOLIDAY"
NOT_STARTED_YET = "NOT STARTED"   # only for today (before working hours end) / future: nothing to judge yet
BADGE_CLASS = {PRESENT: "present", HALF_DAY: "half", ABSENT: "absent", SUNDAY: "sunday", WEEKLY_OFF: "sunday",
               HOLIDAY: "holiday", NOT_STARTED_YET: "pending"}
_STORED_TO_DISPLAY = {
    Attendance.STATUS_FULL_DAY: PRESENT,
    Attendance.STATUS_HALF_DAY: HALF_DAY,
    Attendance.STATUS_SHORT_DAY: ABSENT,
    Attendance.STATUS_IN_PROGRESS: PRESENT,   # day started and still running
}


def is_weekly_off(day):
    """
    A non-working weekday. Uses the admin's "Applicable working days" when saved; otherwise the deployment's
    single weekly-off weekday (None disables the weekly off, used by legacy test fixtures).
    """
    days = working_hours().working_days
    if days is not None:
        return day.weekday() not in days
    off = settings.ATTENDANCE_WEEKLY_OFF_WEEKDAY
    return off is not None and day.weekday() == off


is_sunday = is_weekly_off   # historical name, used by the admin dashboard


def is_weekly_off_legacy(weekday):
    """Is this weekday number off under the deployment default (no admin choice saved)? Used to pre-tick the form."""
    off = settings.ATTENDANCE_WEEKLY_OFF_WEEKDAY
    return off is not None and weekday == off


def display_status(day, rec=None, holiday=None, today=None, now=None):
    """
    THE authoritative day status (templates only display this). Order:
      1 Sunday -> SUNDAY   2 active holiday (and no Start Day) -> HOLIDAY   3 no Start Day -> ABSENT
      4 started: classify the actual worked duration -> PRESENT / HALF DAY (ABSENT if below half-day minimum)
    `holiday` is the ACTIVE Holiday covering `day` (or None); `rec` the Attendance row (or None).
    A day that has not ended yet (today, no record, before working hours end) is NOT_STARTED_YET, not Absent.
    """
    if is_weekly_off(day):
        return SUNDAY if day.weekday() == 6 else WEEKLY_OFF
    if holiday is not None and rec is None:
        return HOLIDAY            # nobody started: Holiday, never Absent. (Work done before a holiday was declared still counts.)
    if rec is None:
        now = now or _now()
        today = today or business_date(now)
        if day > today or (day == today and now < work_end_at(day)):
            return NOT_STARTED_YET
        return ABSENT
    if rec.end_time is None:
        return PRESENT
    return _STORED_TO_DISPLAY.get(rec.attendance_status) or _STORED_TO_DISPLAY[compute_status(rec.worked_duration)]


# ------------------------------------------------------------------ display helpers
def fmt_clock(dt):
    return dt.astimezone(business_tz()).strftime("%I:%M %p") if dt else ""


def fmt_duration(td):
    total = max(int(td.total_seconds()), 0)
    return f"{total // 3600:02d}h {(total % 3600) // 60:02d}m"


def holiday_label(holiday):
    """'20/10/2026' for a single day, '20/10/2026 – 27/10/2026' for a range."""
    if holiday.is_single_day:
        return f"{holiday.start_date:%d/%m/%Y}"
    return f"{holiday.start_date:%d/%m/%Y} – {holiday.end_date:%d/%m/%Y}"


def todays_holiday(now=None):
    """The ACTIVE holiday covering today's business date, or None."""
    return holiday_rules.holiday_for(business_date(now))


# ------------------------------------------------------------------ who is subject to attendance
def requires_attendance(user):
    """Staff are gated. Admins/superusers never are."""
    if not settings.ATTENDANCE_ENFORCED:
        return False
    return bool(user.is_authenticated and not user.is_superuser and not is_admin(user))


# ------------------------------------------------------------------ lunch rules
def lunch_due_at(lunch, wh=None):
    """When the permitted lunch time runs out (the length frozen on the lunch row, else the current setting)."""
    wh = wh or working_hours()
    minutes = lunch.allowed_minutes if lunch.allowed_minutes else wh.lunch_minutes
    return lunch.started_at + datetime.timedelta(minutes=minutes)


def lunch_auto_end_at(lunch, wh=None):
    """
    The exact moment an OPEN lunch is ended automatically: when its permitted time is up, but never later than the
    working end time of its day (the day itself ends then, and a lunch cannot outlast the day).
    """
    wh = wh or working_hours()
    when = lunch_due_at(lunch, wh)
    if wh.auto_end_day:
        when = min(when, work_end_at(lunch.work_date, wh))
    return max(when, lunch.started_at)


def _audit(action, summary, details, target_id):
    from . import services  # local import: services imports models, never this module, but keep the edge lazy
    services.log_audit(None, action, summary, details, "attendance", target_id)


def settle_lunch(lunch, now, wh=None):
    """
    OPEN -> ENDED (automatic) if the permitted time is up. ONE guarded UPDATE that only matches a lunch that is
    still open, so the lazy check, the scheduled job and a manual End Lunch can race and exactly one wins; the
    losers match nothing and change nothing (idempotent). The recorded end is the exact due moment, NOT the moment
    the job happened to run, so a late / restarted scheduler never inflates a lunch. Returns the lunch if THIS call
    ended it, else None.
    """
    wh = wh or working_hours()
    if lunch.ended_at is not None or not wh.auto_lunch_end:
        return None
    due = lunch_auto_end_at(lunch, wh)
    if now <= due:       # exactly at the permitted time the lunch is still inside its allowance
        return None
    if not LunchBreak.objects.filter(pk=lunch.pk, ended_at__isnull=True).update(ended_at=due, auto_ended=True):
        return None
    done = LunchBreak.objects.select_related("user").get(pk=lunch.pk)
    from .models import user_label
    _audit("lunch_auto_end", f"Lunch ended automatically for {user_label(done.user)} on {done.work_date.isoformat()}",
           {"staff": done.user_id, "work_date": done.work_date.isoformat(), "started_at": done.started_at.isoformat(),
            "ended_at": done.ended_at.isoformat(), "permitted_minutes": done.allowed_minutes or wh.lunch_minutes},
           done.pk)
    return done


def _overlap(lunch, start, end):
    """How much of `lunch` lies inside [start, end] (an open lunch is treated as running until `end`)."""
    if lunch is None:
        return datetime.timedelta(0)
    a = max(lunch.started_at, start)
    b = min(lunch.ended_at or end, end)
    return max(b - a, datetime.timedelta(0))


def worked_between(user_id, work_date, start, end, wh=None):
    """
    Net working time between two instants: elapsed time minus the recorded lunch that falls inside it. Lunch is never
    working time (unless the admin switched the deduction off). Used by End Day, auto End Day and admin corrections,
    so every path calculates a day identically.
    """
    wh = wh or working_hours()
    total = max(end - start, datetime.timedelta(0))
    if wh.deduct_lunch:
        total -= _overlap(LunchBreak.objects.filter(user_id=user_id, work_date=work_date).first(), start, end)
    return max(total, datetime.timedelta(0))


# ------------------------------------------------------------------ core transitions
def _finalize(record_pk, end_time, auto, evidence=None):
    """
    ACTIVE -> ENDED, as one guarded UPDATE: it only matches a row that is still
    open, so a second finalize (double click, second tab, cron racing a manual
    End) matches nothing and can never overwrite an already-final record.
    A lunch still open at that moment is closed first (it cannot outlast the day) and its length is deducted from the
    worked time. Returns the fresh record, or None if it was not open.
    """
    rec = Attendance.objects.get(pk=record_pk)
    end_time = max(end_time, rec.start_time)
    wh = working_hours()
    lunch = LunchBreak.objects.select_for_update().filter(user_id=rec.user_id, work_date=rec.work_date).first()
    if lunch is not None and lunch.ended_at is None:
        if settle_lunch(lunch, end_time, wh) is None:      # not yet due: the day ends first, so lunch ends with it
            LunchBreak.objects.filter(pk=lunch.pk, ended_at__isnull=True).update(
                ended_at=max(end_time, lunch.started_at), auto_ended=bool(auto))
    duration = worked_between(rec.user_id, rec.work_date, rec.start_time, end_time, wh)
    extra = evidence.end_fields() if evidence is not None else {}
    updated = Attendance.objects.filter(pk=record_pk, end_time__isnull=True).update(
        end_time=end_time,
        worked_duration=duration,
        attendance_status=compute_status(duration),
        auto_ended=auto,
        updated_at=timezone.now(),
        **extra,
    )
    if not updated:
        return None
    done = Attendance.objects.select_related("user").get(pk=record_pk)
    if auto:
        from .models import user_label
        _audit("attendance_auto_end",
               f"Day ended automatically for {user_label(done.user)} on {done.work_date.isoformat()}",
               {"staff": done.user_id, "work_date": done.work_date.isoformat(), "ended_at": done.end_time.isoformat(),
                "worked_seconds": int(duration.total_seconds()), "status": done.attendance_status}, done.pk)
    return done


def _settle_overdue(user, now):
    """
    Lazy safety net (runs on start / end / every request of a staff member with an open day): ends this user's lunch
    when its permitted time is up and auto-ends open days whose working end has passed. Both are no-ops unless the
    admin has the matching switch on.
    """
    wh = working_hours()
    for lunch in LunchBreak.objects.select_for_update().filter(user=user, ended_at__isnull=True):
        settle_lunch(lunch, now, wh)
    if not wh.auto_end_day:
        return
    for rec in Attendance.objects.select_for_update().filter(user=user, end_time__isnull=True):
        limit = work_end_at(rec.work_date, wh)
        if now >= limit:
            _finalize(rec.pk, limit, auto=True)


def start_day(user, evidence=None, override_by=None, override_reason=""):
    """
    NOT_STARTED -> ACTIVE.

    `evidence` is what crm.attendance_verify measured (already judged by the
    caller; this function only stores it). `override_by` is set only by the
    admin-override endpoint. `user` is always the authenticated staff member
    (or, for an override, the staff member the admin chose) - never a
    browser-supplied id.
    """
    now = _now()
    work_date = business_date(now)
    if now >= work_end_at(work_date):
        raise OutsideWorkingHours()
    extra = {}
    if override_by is not None:
        extra = {
            "start_verification": Attendance.VERIFY_OVERRIDE,
            "override_by": override_by,
            "override_reason": (override_reason or "")[:255],
        }
        if evidence is not None:
            extra.update({k: v for k, v in evidence.start_fields().items() if k != "start_verification"})
    elif evidence is not None:
        extra = evidence.start_fields()
    with transaction.atomic():
        # Per-user lock: serialises simultaneous Start/End requests from two
        # tabs (row lock on Postgres; SQLite serialises writers itself).
        get_user_model().objects.select_for_update().get(pk=user.pk)
        _settle_overdue(user, now)
        existing = Attendance.objects.filter(user=user, work_date=work_date).first()
        if existing:
            raise AlreadyEnded() if existing.end_time else AlreadyStarted()
        if Attendance.objects.filter(user=user, end_time__isnull=True).exists():
            # Only possible when the admin switched automatic End Day OFF and yesterday was never ended.
            raise PreviousDayOpen()
        # THE holiday gate. Every way of starting a day (staff Start Day, direct POST, admin
        # override) ends up here, so nothing the browser sends can get around it. It sits inside
        # the transaction and only guards *creating* a record: an existing record is never touched.
        holiday = holiday_rules.holiday_for(work_date)
        if holiday is not None:
            raise HolidayBlocked(holiday)
        try:
            with transaction.atomic():  # savepoint, so an IntegrityError doesn't poison the outer txn
                return Attendance.objects.create(user=user, work_date=work_date, start_time=now, **extra)
        except IntegrityError:  # the DB unique constraint is the final backstop
            raise AlreadyStarted()


def end_day(user, evidence=None):
    now = _now()
    with transaction.atomic():
        get_user_model().objects.select_for_update().get(pk=user.pk)
        _settle_overdue(user, now)
        rec = Attendance.objects.select_for_update().filter(user=user, end_time__isnull=True).first()
        if rec is None:
            if Attendance.objects.filter(user=user, work_date=business_date(now)).exists():
                raise AlreadyEnded()
            raise NotStarted()
        done = _finalize(rec.pk, now, auto=False, evidence=evidence)
        if done is None:
            raise AlreadyEnded()
        return done


def auto_end_lunches(now=None):
    """Ends EVERY staff member's lunch whose permitted time is up (exact due moment, idempotent). Returns how many."""
    now = now or _now()
    wh = working_hours()
    if not wh.auto_lunch_end:
        return 0
    ended = 0
    for pk in list(LunchBreak.objects.filter(ended_at__isnull=True).values_list("pk", flat=True)):
        with transaction.atomic():
            lunch = LunchBreak.objects.select_for_update().filter(pk=pk, ended_at__isnull=True).first()
            if lunch and settle_lunch(lunch, now, wh):
                ended += 1
    return ended


def auto_end_overdue(now=None):
    """
    Ends EVERY staff member's open record whose work-end time has passed,
    stamping end_time at the official working end (not the moment the job happened
    to run) and auto_ended=True. Idempotent and safe to run any number of times.
    Does nothing while the admin has automatic End Day switched off.
    """
    now = now or _now()
    wh = working_hours()
    if not wh.auto_end_day:
        return 0
    ended = 0
    for pk, work_date in list(Attendance.objects.filter(end_time__isnull=True).values_list("pk", "work_date")):
        limit = work_end_at(work_date, wh)
        if now < limit:
            continue
        with transaction.atomic():
            rec = Attendance.objects.select_for_update().filter(pk=pk, end_time__isnull=True).first()
            if rec and _finalize(rec.pk, limit, auto=True):
                ended += 1
    return ended


def run_automation(now=None):
    """What the scheduled job runs: automatic End Lunch first, then automatic End Day. Returns (lunches, days) ended."""
    now = now or _now()
    return auto_end_lunches(now), auto_end_overdue(now)


# ------------------------------------------------------------------ state lookup
def get_state(user):
    """Returns (state, record). Lazily settles an overdue lunch / open day first (the safety net behind the job)."""
    now = _now()
    today = business_date(now)
    wh = working_hours()
    rows = list(Attendance.objects.filter(user=user).filter(Q(work_date=today) | Q(end_time__isnull=True)))
    open_rows = [r for r in rows if r.end_time is None]
    due = wh.auto_end_day and any(now >= work_end_at(r.work_date, wh) for r in open_rows)
    if not due and open_rows and wh.auto_lunch_end:
        # one cheap indexed read; the (locking) settlement below only runs when a lunch is really due
        lunch = LunchBreak.objects.filter(user=user, ended_at__isnull=True).first()
        due = bool(lunch and now > lunch_auto_end_at(lunch, wh))
    if due:
        with transaction.atomic():
            _settle_overdue(user, now)
        rows = list(Attendance.objects.filter(user=user).filter(Q(work_date=today) | Q(end_time__isnull=True)))
    active = next((r for r in rows if r.end_time is None), None)
    if active:
        return STATE_ACTIVE, active
    todays = next((r for r in rows if r.work_date == today), None)
    if todays:
        return STATE_ENDED, todays
    return STATE_NOT_STARTED, None


def request_state(request):
    """get_state() cached on the request so middleware + sidebar share one lookup."""
    cached = getattr(request, "_attendance_cache", None)
    if cached is None:
        cached = get_state(request.user)
        request._attendance_cache = cached
    return cached


def lunch_info(user_id, record, now=None, wh=None):
    """Display-ready lunch facts for one staff day (server-computed; the browser only ticks the countdown)."""
    now = now or _now()
    wh = wh or working_hours()
    info = {"taken": False, "on_lunch": False, "auto_enabled": wh.auto_lunch_end,
            "allowed_minutes": wh.lunch_minutes, "started_label": "", "ended_label": "", "ends_at_label": "",
            "remaining_seconds": None, "auto_ended": False, "notice": False, "duration_label": ""}
    if record is None:
        return info
    lunch = LunchBreak.objects.filter(user_id=user_id, work_date=record.work_date).first()
    if lunch is None:
        return info
    info.update(taken=True, started_label=fmt_clock(lunch.started_at), auto_ended=lunch.auto_ended,
                allowed_minutes=lunch.allowed_minutes or wh.lunch_minutes, lunch_pk=lunch.pk)
    if lunch.ended_at is None:
        target = lunch_auto_end_at(lunch, wh) if wh.auto_lunch_end else lunch_due_at(lunch, wh)
        info.update(on_lunch=True, ends_at_label=fmt_clock(target),
                    remaining_seconds=max(int((target - now).total_seconds()), 0))
    else:
        info.update(ended_label=fmt_clock(lunch.ended_at), duration_label=fmt_duration(lunch.ended_at - lunch.started_at),
                    notice=bool(lunch.auto_ended and not lunch.auto_end_notice_seen))
    return info


def describe(state, record):
    """Display-ready dict for templates (server-computed; the browser only ticks it)."""
    now = _now()
    today = business_date(now)
    wh = working_hours()
    info = {
        "state": state,
        "work_start_label": fmt_clock(work_start_at(today, wh)),
        "work_end_label": fmt_clock(work_end_at(today, wh)),
        "scheduled_end_label": fmt_clock(work_end_at(record.work_date if record else today, wh)),
        "can_start": state == STATE_NOT_STARTED and now < work_end_at(today, wh),
        "auto_end_day_enabled": wh.auto_end_day,
        "auto_lunch_enabled": wh.auto_lunch_end,
        "lunch_minutes": wh.lunch_minutes,
    }
    holiday = holiday_rules.holiday_for(today)
    if holiday is not None:
        info["holiday"] = holiday
        info["holiday_label"] = holiday_label(holiday)
        info["is_holiday"] = True
        info["can_start"] = False  # display only - start_day() enforces it independently
    if record:
        info["started_label"] = fmt_clock(record.start_time)
        info["lunch"] = lunch_info(record.user_id, record, now, wh)
        if record.end_time is None:
            elapsed = now - record.start_time
            info["worked_label"] = fmt_duration(elapsed)
            info["elapsed_seconds"] = max(int(elapsed.total_seconds()), 0)
            info["seconds_to_auto_end"] = max(int((work_end_at(record.work_date, wh) - now).total_seconds()), 0)
        else:
            info["ended_label"] = fmt_clock(record.end_time)
            info["duration_label"] = fmt_duration(record.worked_duration)
            info["status_label"] = display_status(record.work_date, record, holiday_rules.holiday_for(record.work_date))
            info["auto_ended"] = record.auto_ended
    return info
