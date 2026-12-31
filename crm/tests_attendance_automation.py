"""
Attendance automation: admin working hours, automatic End Lunch, automatic End Day, lunch-aware calculation,
idempotence, recovery after missed jobs, permissions and admin monitoring.

The server clock is frozen with Clock (patches attendance._now), exactly like the other attendance suites.
"""
import csv
import datetime
import io
from io import StringIO
from unittest import mock
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from . import attendance, attendance_admin as aa, staff_activity as sa
from .models import Attendance, AuditLog, Holiday, LunchBreak, Setting
from .settings_store import set_setting

User = get_user_model()
IST = ZoneInfo("Asia/Kolkata")
D = datetime.date


def at(h, m=0, day=27, month=9, year=2026):
    return datetime.datetime(year, month, day, h, m, tzinfo=IST)


class Clock:
    def __init__(self, when):
        self.when = when
        self._p = mock.patch.object(attendance, "_now", lambda: self.when)

    def __enter__(self):
        self._p.start()
        return self

    def __exit__(self, *a):
        self._p.stop()


@override_settings(ATTENDANCE_WEEKLY_OFF_WEEKDAY=None)
class Base(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("boss", password="pw", is_superuser=True, is_staff=True)
        self.staff = User.objects.create_user("rahul", password="pw", first_name="Rahul")
        self.other = User.objects.create_user("amit", password="pw", first_name="Amit")

    def start(self, when, user=None):
        with Clock(when):
            return attendance.start_day(user or self.staff)

    def end(self, when, user=None):
        with Clock(when):
            return attendance.end_day(user or self.staff)

    def lunch_start(self, when, user=None):
        with Clock(when):
            return sa.start_lunch(user or self.staff)

    def lunch_end(self, when, user=None):
        with Clock(when):
            return sa.end_lunch(user or self.staff)

    def state(self, when, user=None):
        with Clock(when):
            return attendance.get_state(user or self.staff)

    def automation(self, when):
        with Clock(when):
            return attendance.run_automation()

    def lunch(self, user=None):
        return LunchBreak.objects.get(user=user or self.staff)

    def rec(self, user=None):
        return Attendance.objects.get(user=user or self.staff)


# ---------------------------------------------------------------------------------------------------------------
class WorkingHoursConfigTests(Base):
    def test_defaults_come_from_deployment_settings(self):
        wh = attendance.working_hours()
        self.assertEqual((wh.start, wh.end), (datetime.time(10, 0), datetime.time(19, 0)))
        self.assertEqual(wh.lunch_minutes, 50)
        self.assertTrue(wh.auto_lunch_end and wh.auto_end_day and wh.deduct_lunch)
        self.assertIsNone(wh.working_days)

    def test_saved_values_override_defaults_and_apply_immediately(self):
        set_setting("wh_end", "18:00"); set_setting("wh_lunch_minutes", "30"); set_setting("wh_start", "09:30")
        wh = attendance.working_hours()
        self.assertEqual((wh.start, wh.end, wh.lunch_minutes), (datetime.time(9, 30), datetime.time(18, 0), 30))
        self.assertEqual(attendance.work_end_at(D(2026, 9, 27)), at(18))

    def test_garbage_stored_values_fall_back_safely(self):
        set_setting("wh_end", "banana"); set_setting("wh_lunch_minutes", "-4"); set_setting("wh_working_days", "9,x")
        wh = attendance.working_hours()
        self.assertEqual(wh.end, datetime.time(19, 0))
        self.assertEqual(wh.lunch_minutes, 50)
        self.assertIsNone(wh.working_days)

    def test_thresholds_are_configurable_and_defaults_preserved(self):
        self.assertEqual(attendance.compute_status(datetime.timedelta(hours=6, minutes=30)), "full_day")   # 390 = 480-90
        self.assertEqual(attendance.compute_status(datetime.timedelta(hours=6, minutes=29)), "half_day")
        self.assertEqual(attendance.compute_status(datetime.timedelta(hours=3, minutes=59)), "short_day")
        set_setting("wh_full_day_min_minutes", "300"); set_setting("wh_half_day_min_minutes", "120")
        self.assertEqual(attendance.compute_status(datetime.timedelta(hours=5)), "full_day")
        self.assertEqual(attendance.compute_status(datetime.timedelta(hours=2)), "half_day")


class SettingsFormTests(Base):
    def setUp(self):
        super().setUp()
        self.c = Client(); self.c.force_login(self.admin)
        self.url = reverse("settings_page") + "?section=attendance"

    def good(self, **over):
        data = {"section": "attendance", "form": "working_hours", "wh_start": "09:00", "wh_end": "18:30", "wh_lunch_minutes": "45",
                "wh_day": ["0", "1", "2", "3", "4"], "wh_auto_lunch_end": "on", "wh_auto_end_day": "on",
                "wh_deduct_lunch": "on", "wh_full_day_min_minutes": "400", "wh_half_day_min_minutes": "200"}
        data.update(over)
        return data

    def test_admin_can_save_without_code_change_and_it_is_audited(self):
        self.c.post(self.url, self.good())
        wh = attendance.working_hours()
        self.assertEqual((wh.start, wh.end, wh.lunch_minutes), (datetime.time(9), datetime.time(18, 30), 45))
        self.assertEqual(wh.working_days, frozenset({0, 1, 2, 3, 4}))
        self.assertEqual((wh.full_day_min_minutes, wh.half_day_min_minutes), (400, 200))
        self.assertTrue(AuditLog.objects.filter(action="settings_changed", summary__icontains="Working hours").exists())

    def test_toggles_can_be_switched_off(self):
        data = self.good(); [data.pop(k) for k in ("wh_auto_lunch_end", "wh_auto_end_day", "wh_deduct_lunch")]
        self.c.post(self.url, data)
        wh = attendance.working_hours()
        self.assertFalse(wh.auto_lunch_end or wh.auto_end_day or wh.deduct_lunch)

    def test_invalid_input_saves_nothing(self):
        for bad in ({"wh_end": "08:00"}, {"wh_lunch_minutes": "x"}, {"wh_lunch_minutes": "2"}, {"wh_day": []},
                    {"wh_half_day_min_minutes": "500"}, {"wh_start": "nope"}, {"wh_lunch_minutes": "600"}):
            self.c.post(self.url, self.good(**bad))
            self.assertFalse(Setting.objects.filter(key__startswith="wh_").exists(), bad)

    def test_staff_cannot_change_working_hours(self):
        c = Client(); c.force_login(self.staff)
        self.start(at(10))   # no-op for http; staff has no attendance gate on /settings/
        c.post(self.url, self.good())
        self.assertFalse(Setting.objects.filter(key__startswith="wh_").exists())

    def test_page_renders_for_admin(self):
        r = self.c.get(self.url)
        self.assertContains(r, "Automatic End Lunch")
        self.assertContains(r, "Applicable working days")


# ---------------------------------------------------------------------------------------------------------------
class AutoLunchTests(Base):
    def setUp(self):
        super().setUp()
        self.start(at(10))

    def test_lunch_row_freezes_permitted_minutes(self):
        self.lunch_start(at(13))
        self.assertEqual(self.lunch().allowed_minutes, 50)

    def test_not_ended_before_due_ended_exactly_at_due(self):
        self.lunch_start(at(13))
        self.assertEqual(self.state(at(13, 49))[0], attendance.STATE_ACTIVE)
        self.assertIsNone(self.lunch().ended_at)
        self.assertIsNone(self.lunch().ended_at)             # exactly at the permitted time: still inside the allowance
        self.state(at(13, 51))
        l = self.lunch()
        self.assertEqual(l.ended_at, at(13, 50)); self.assertTrue(l.auto_ended)

    def test_browser_closed_job_records_exact_due_moment_even_when_late(self):
        self.lunch_start(at(13))
        lunches, days = self.automation(at(16, 7))        # job only ran 2h17m later
        self.assertEqual((lunches, days), (1, 0))
        self.assertEqual(self.lunch().ended_at, at(13, 50))

    def test_idempotent_and_audited_once(self):
        self.lunch_start(at(13))
        self.assertEqual(self.automation(at(14))[0], 1)
        first = self.lunch().ended_at
        self.assertEqual(self.automation(at(15))[0], 0)
        self.assertEqual(self.lunch().ended_at, first)
        self.assertEqual(AuditLog.objects.filter(action="lunch_auto_end").count(), 1)

    def test_stale_copy_cannot_overwrite_a_manual_end(self):
        self.lunch_start(at(13))
        stale = self.lunch()
        self.lunch_end(at(13, 20))                         # staff returns early
        with Clock(at(14)):
            self.assertIsNone(attendance.settle_lunch(stale, at(14)))
        self.assertEqual(self.lunch().ended_at, at(13, 20)); self.assertFalse(self.lunch().auto_ended)

    def test_changing_duration_does_not_rewrite_running_lunch_but_new_lunches_use_it(self):
        self.lunch_start(at(13))
        set_setting("wh_lunch_minutes", "20")
        self.state(at(13, 30))
        self.assertIsNone(self.lunch().ended_at)           # still on its original 50 minutes
        self.state(at(13, 51))
        self.assertEqual(self.lunch().ended_at, at(13, 50))
        u = self.other; self.start(at(10), u); self.lunch_start(at(13), u)
        self.assertEqual(self.lunch(u).allowed_minutes, 20)

    def test_switch_off_leaves_lunch_manual(self):
        set_setting("wh_auto_lunch_end", False)
        self.lunch_start(at(13))
        self.assertEqual(self.automation(at(16))[0], 0)
        self.assertIsNone(self.lunch().ended_at)
        self.lunch_end(at(16))
        self.assertEqual(self.lunch().ended_at, at(16)); self.assertFalse(self.lunch().auto_ended)

    def test_manual_end_after_auto_end_gives_clear_message(self):
        self.lunch_start(at(13))
        with self.assertRaisesMessage(sa.LunchError, "already ended automatically at 01:50 PM"):
            self.lunch_end(at(14))

    def test_early_manual_end_is_respected(self):
        self.lunch_start(at(13))
        self.lunch_end(at(13, 15))
        self.assertEqual(self.lunch().ended_at, at(13, 15))
        self.assertEqual(self.automation(at(15))[0], 0)

    def test_one_staff_member_never_affects_another(self):
        self.start(at(10), self.other); self.lunch_start(at(13)); self.lunch_start(at(13, 30), self.other)
        self.state(at(13, 55))
        self.assertTrue(self.lunch().ended_at); self.assertIsNone(self.lunch(self.other).ended_at)

    def test_lunch_cannot_outlast_the_day(self):
        self.lunch_start(at(18, 30))                       # 50 min would end 19:20, after working end 19:00
        self.automation(at(19, 30))
        self.assertEqual(self.lunch().ended_at, at(19)); self.assertEqual(self.rec().end_time, at(19))

    def test_remaining_time_is_reported(self):
        self.lunch_start(at(13))
        with Clock(at(13, 20)):
            info = attendance.lunch_info(self.staff.pk, self.rec())
        self.assertTrue(info["on_lunch"]); self.assertEqual(info["remaining_seconds"], 30 * 60)

    def test_notice_shown_once_then_dismissed(self):
        self.lunch_start(at(13)); self.state(at(14))
        c = Client(); c.force_login(self.staff)
        with Clock(at(14, 1)):
            r = c.get(reverse("dashboard"))
            self.assertContains(r, "Your lunch ended automatically at 01:50 PM")
            c.post(reverse("lunch_notice_dismiss"), {"next": "/"})
            self.assertNotContains(c.get(reverse("dashboard")), "Your lunch ended automatically")

    def test_activity_monitoring_uses_the_frozen_window(self):
        self.lunch_start(at(13))
        with Clock(at(13, 40)):
            self.assertTrue(sa.lunch_is_valid(self.lunch(), at(13, 40)))
        self.state(at(14))
        with Clock(at(14)):
            self.assertFalse(sa.lunch_is_valid(self.lunch(), at(14)))


# ---------------------------------------------------------------------------------------------------------------
class AutoEndDayTests(Base):
    def test_job_ends_open_day_at_official_end_with_lunch_deducted(self):
        self.start(at(10)); self.lunch_start(at(13))
        lunches, days = self.automation(at(21, 40))        # job ran very late; phone/browser long gone
        self.assertEqual(days, 1)
        r = self.rec()
        self.assertEqual(r.end_time, at(19)); self.assertTrue(r.auto_ended)
        self.assertEqual(r.worked_duration, datetime.timedelta(hours=9) - datetime.timedelta(minutes=50))
        self.assertEqual(r.attendance_status, "full_day")

    def test_automatic_end_never_makes_a_full_day_by_itself(self):
        self.start(at(17)); self.automation(at(19, 5))
        r = self.rec()
        self.assertTrue(r.auto_ended); self.assertEqual(r.worked_duration, datetime.timedelta(hours=2))
        self.assertEqual(r.attendance_status, "short_day")
        self.assertEqual(attendance.display_status(r.work_date, r), attendance.ABSENT)

    def test_lunch_is_never_counted_as_working_time(self):
        self.start(at(10)); self.lunch_start(at(12)); self.lunch_end(at(12, 40)); r = self.end(at(16))
        self.assertEqual(r.worked_duration, datetime.timedelta(hours=5, minutes=20))
        self.assertEqual(r.attendance_status, "half_day")        # 320 min: below the 390 full-day rule, above 240

    def test_lunch_deduction_changes_class_at_threshold(self):
        self.start(at(10)); self.lunch_start(at(12)); self.lunch_end(at(12, 45))
        r = self.end(at(16, 45))                                  # 6h45 elapsed, 6h00 worked (< 390)
        self.assertEqual(r.worked_duration, datetime.timedelta(hours=6))
        self.assertEqual(r.attendance_status, "half_day")

    def test_deduction_can_be_switched_off(self):
        set_setting("wh_deduct_lunch", False)
        self.start(at(10)); self.lunch_start(at(12)); self.lunch_end(at(12, 45))
        self.assertEqual(self.end(at(16, 45)).worked_duration, datetime.timedelta(hours=6, minutes=45))

    def test_manual_end_day_while_on_lunch_closes_lunch_there(self):
        self.start(at(10)); self.lunch_start(at(13))
        r = self.end(at(13, 20))
        l = self.lunch()
        self.assertEqual(l.ended_at, at(13, 20)); self.assertFalse(l.auto_ended)
        self.assertEqual(r.worked_duration, datetime.timedelta(hours=3))

    def test_auto_day_end_while_on_manual_lunch_closes_it(self):
        set_setting("wh_auto_lunch_end", False)
        self.start(at(10)); self.lunch_start(at(18, 30)); self.automation(at(20))
        self.assertEqual(self.lunch().ended_at, at(19)); self.assertTrue(self.lunch().auto_ended)
        self.assertEqual(self.rec().worked_duration, datetime.timedelta(hours=8, minutes=30))

    def test_duplicate_execution_is_harmless(self):
        self.start(at(10))
        self.assertEqual(self.automation(at(19, 10))[1], 1)
        snap = Attendance.objects.values().get()
        self.assertEqual(self.automation(at(19, 20))[1], 0)
        self.assertEqual(Attendance.objects.values().get(), snap)
        self.assertEqual(AuditLog.objects.filter(action="attendance_auto_end").count(), 1)

    def test_not_ended_before_working_end(self):
        self.start(at(10))
        self.assertEqual(self.automation(at(18, 59))[1], 0)
        self.assertIsNone(self.rec().end_time)

    def test_changed_working_end_is_used_by_the_job(self):
        self.start(at(10)); set_setting("wh_end", "17:30")
        self.automation(at(18))
        self.assertEqual(self.rec().end_time, at(17, 30))

    def test_switch_off_means_no_automatic_end_and_no_second_open_day(self):
        set_setting("wh_auto_end_day", False)
        self.start(at(10, day=27))
        self.assertEqual(self.automation(at(21))[1], 0)
        self.assertIsNone(self.rec().end_time)
        with Clock(at(10, day=28)):
            with self.assertRaises(attendance.PreviousDayOpen):
                attendance.start_day(self.staff)
        self.assertEqual(Attendance.objects.count(), 1)           # nothing deleted, nothing duplicated

    def test_lazy_safety_net_when_staff_returns_without_scheduler(self):
        self.start(at(10))
        state, rec = self.state(at(19, 30))
        self.assertEqual(state, attendance.STATE_ENDED)
        self.assertEqual(rec.end_time, at(19)); self.assertTrue(rec.auto_ended)

    def test_recovery_after_scheduler_outage_catches_everything(self):
        self.start(at(10)); self.lunch_start(at(13)); self.start(at(10), self.other)
        self.assertEqual(self.automation(at(23, 59)), (1, 2))
        self.assertEqual(Attendance.objects.filter(end_time__isnull=True).count(), 0)

    def test_second_day_after_missed_job_still_correct(self):
        self.start(at(10, day=27)); self.start(at(10, day=28))   # day 27 left open (job missed)
        self.assertEqual(self.rec_by(27).end_time, at(19, day=27))

    def rec_by(self, day):
        return Attendance.objects.get(user=self.staff, work_date=D(2026, 9, day))

    def test_command_output_and_no_records_deleted(self):
        self.start(at(10)); self.lunch_start(at(13))
        out = StringIO()
        with Clock(at(20)):
            call_command("auto_end_attendance", stdout=out)
        self.assertIn("Auto-ended 1 attendance record(s). Auto-ended 1 lunch break(s).", out.getvalue())
        self.assertEqual(Attendance.objects.count(), 1); self.assertEqual(LunchBreak.objects.count(), 1)

    def test_admin_correction_recomputes_with_lunch_deducted(self):
        from . import attendance_admin as aa_
        self.start(at(10)); self.lunch_start(at(13)); self.automation(at(20))
        with Clock(at(21)):
            aa_.apply_correction(self.rec().pk, self.admin, end="17:00", reason="left early")
        self.assertEqual(self.rec().worked_duration, datetime.timedelta(hours=7) - datetime.timedelta(minutes=50))

    def test_timezone_handling_utc_inputs_equal_ist(self):
        start_utc = at(10).astimezone(datetime.timezone.utc); end_utc = at(18).astimezone(datetime.timezone.utc)
        self.start(at(10)); self.lunch_start(at(12)); self.lunch_end(at(12, 30))
        self.assertEqual(attendance.worked_between(self.staff.pk, D(2026, 9, 27), start_utc, end_utc),
                         datetime.timedelta(hours=7, minutes=30))
        self.assertEqual(self.rec().work_date, D(2026, 9, 27))
        self.assertIsNotNone(self.lunch().started_at.tzinfo)


# ---------------------------------------------------------------------------------------------------------------
class WorkingDaysAndHolidayTests(Base):
    def test_default_remains_sunday_only(self):
        with override_settings(ATTENDANCE_WEEKLY_OFF_WEEKDAY=6):
            self.assertTrue(attendance.is_weekly_off(D(2026, 9, 27)))
            self.assertFalse(attendance.is_weekly_off(D(2026, 9, 26)))

    def test_admin_chosen_working_days_make_saturday_a_weekly_off(self):
        set_setting("wh_working_days", "0,1,2,3,4")
        today = D(2026, 9, 28)
        self.assertEqual(attendance.display_status(D(2026, 9, 26), None, None, today), attendance.WEEKLY_OFF)
        self.assertEqual(attendance.display_status(D(2026, 9, 27), None, None, today), attendance.SUNDAY)
        self.assertEqual(attendance.display_status(D(2026, 9, 25), None, None, today), attendance.ABSENT)

    def test_holiday_still_wins_over_absent_and_blocks_start(self):
        Holiday.objects.create(name="Diwali", start_date=D(2026, 9, 27), end_date=D(2026, 9, 27), is_active=True, created_by=self.admin)
        with Clock(at(10)):
            with self.assertRaises(attendance.HolidayBlocked):
                attendance.start_day(self.staff)


# ---------------------------------------------------------------------------------------------------------------
class StaffUiAndPermissionTests(Base):
    def setUp(self):
        super().setUp()
        self.c = Client(); self.c.force_login(self.staff)
        self.start(at(10))

    def test_sidebar_shows_hours_scheduled_end_and_lunch_remaining(self):
        with Clock(at(13)):
            self.c.post(reverse("lunch_start"))
        with Clock(at(13, 10)):
            r = self.c.get(reverse("dashboard"))
        self.assertContains(r, "Day ends automatically at 07:00 PM")
        self.assertContains(r, "Ends automatically at 01:50 PM")
        self.assertContains(r, "attLunchLeft")
        self.assertContains(r, "End Lunch early")

    def test_status_endpoint_reflects_server_truth(self):
        with Clock(at(13)):
            self.c.post(reverse("lunch_start"))
        with Clock(at(13, 20)):
            j = self.c.get(reverse("attendance_status")).json()
        self.assertTrue(j["lunch"]["on_lunch"]); self.assertEqual(j["lunch"]["remaining_seconds"], 30 * 60)
        with Clock(at(13, 51)):
            j = self.c.get(reverse("attendance_status")).json()
        self.assertFalse(j["lunch"]["on_lunch"]); self.assertTrue(j["lunch"]["auto_ended"]); self.assertTrue(j["lunch"]["notice"])

    def test_status_endpoint_after_auto_end_day_and_anonymous(self):
        with Clock(at(19, 30)):
            j = self.c.get(reverse("attendance_status")).json()
            self.assertEqual(j["state"], "ended"); self.assertTrue(j["day_auto_ended"])
            page = self.c.get(reverse("attendance"))
        self.assertContains(page, "Your day was ended automatically at 07:00 PM")
        self.assertEqual(Client().get(reverse("attendance_status")).status_code, 401)

    def test_conflicting_manual_actions_are_rejected(self):
        with Clock(at(13)):
            self.c.post(reverse("lunch_start")); self.c.post(reverse("lunch_start"))
        self.assertEqual(LunchBreak.objects.count(), 1)
        with Clock(at(15)):
            r = self.c.post(reverse("lunch_end"), follow=True)       # already auto-ended
        self.assertContains(r, "already ended automatically")

    def test_staff_cannot_open_admin_monitoring(self):
        with Clock(at(11)):
            self.assertEqual(self.c.get(reverse("staff_attendance")).status_code, 403)

    def test_dismiss_only_touches_own_lunch(self):
        self.start(at(10), self.other); self.lunch_start(at(13)); self.lunch_start(at(13), self.other); self.state(at(14)); self.state(at(14), self.other)
        with Clock(at(14, 1)):
            self.c.post(reverse("lunch_notice_dismiss"))
        self.assertTrue(self.lunch().auto_end_notice_seen); self.assertFalse(self.lunch(self.other).auto_end_notice_seen)

    def test_existing_start_and_end_day_flow_over_http(self):
        c = Client(); c.force_login(self.other)
        with Clock(at(10, 5)):
            c.post(reverse("attendance_start"))
        with Clock(at(17)):
            c.post(reverse("attendance_end"))
        r = Attendance.objects.get(user=self.other)
        self.assertEqual(r.start_time, at(10, 5)); self.assertEqual(r.end_time, at(17)); self.assertFalse(r.auto_ended)


class AdminMonitoringTests(Base):
    def setUp(self):
        super().setUp()
        self.c = Client(); self.c.force_login(self.admin)
        self.start(at(10)); self.start(at(10), self.other)
        self.lunch_start(at(13), self.other)

    def page(self, when, **q):
        with Clock(when):
            return self.c.get(reverse("staff_attendance"), {"date": "27/09/2026", **q})

    def test_cards_show_on_lunch_and_auto_lunch_counts(self):
        r = self.page(at(13, 20))
        self.assertEqual(r.context["summary"]["on_lunch"], 1)
        self.assertEqual(r.context["summary"]["working"], 2)
        r = self.page(at(14))
        self.assertEqual(r.context["summary"]["on_lunch"], 0)
        self.assertEqual(r.context["summary"]["lunch_auto_ended"], 1)

    def test_dashboard_catches_up_missed_job_and_lists_ended_and_auto(self):
        r = self.page(at(19, 30))
        s = r.context["summary"]
        self.assertEqual((s["ended"], s["auto_ended"], s["working"]), (2, 2, 0))
        self.assertContains(r, "Lunch")
        row = next(x for x in r.context["rows"] if x.user.pk == self.other.pk)
        self.assertIn("Lunch ended automatically", row.notes); self.assertIn("Day ended automatically", row.notes)
        self.assertEqual(row.lunch_minutes, 50)
        self.assertEqual(row.worked_hours, round((9 * 60 - 50) / 60, 2))

    def test_export_has_lunch_and_notes_columns(self):
        with Clock(at(19, 30)):
            r = self.c.get(reverse("staff_attendance_export"), {"date": "27/09/2026", "lunch": "1"})
        self.assertEqual(r.status_code, 200)
        rows = list(csv.reader(io.StringIO(b"".join(r.streaming_content).decode() if r.streaming else r.content.decode())))
        self.assertEqual(rows[0][-2:], ["Lunch (min)", "Notes"])
        self.assertIn("50", [x[-2] for x in rows[1:]])

    def test_detail_page_shows_lunch(self):
        with Clock(at(19, 30)):
            self.automation(at(19, 30))
            r = self.c.get(reverse("staff_attendance_detail", args=[self.rec(self.other).pk]))
        self.assertContains(r, "Lunch"); self.assertContains(r, "permitted 50 min")
