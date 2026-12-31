from django.conf import settings

from . import attendance, staff_activity


def attendance_widget(request):
    """Sidebar attendance control — only for staff who are subject to attendance."""
    user = getattr(request, "user", None)
    if user is None or not attendance.requires_attendance(user):
        return {}
    state, record = attendance.request_state(request)
    info = attendance.describe(state, record)
    ctx = {"attendance": info}
    if state == attendance.STATE_ACTIVE and settings.ACTIVITY_MONITORING_ENABLED:
        ctx["activity_cfg"] = {
            "heartbeat": settings.ACTIVITY_HEARTBEAT_SECONDS, "report_min": settings.ACTIVITY_REPORT_MIN_SECONDS,
            "warn_minutes": settings.ACTIVITY_WARNING_MINUTES, "inactive_minutes": settings.ACTIVITY_INACTIVITY_MINUTES,
        }
        ctx["lunch"] = info.get("lunch") or {"on_lunch": False, "taken": False, "started_label": ""}
    return ctx
