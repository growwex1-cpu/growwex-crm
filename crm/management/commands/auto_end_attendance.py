from django.core.management.base import BaseCommand

from crm import attendance
from tenancy.commands import per_organization


@per_organization
class Command(BaseCommand):
    help = (
        "Attendance automation pass (idempotent - schedule it as often as you like, every 1-5 minutes is ideal): "
        "(1) ends every lunch whose permitted time is up, recording the exact due moment; "
        "(2) ends every still-open attendance day whose working end time has passed (end_time = the official working "
        "end, auto_ended=True, lunch deducted, status calculated). Each step does nothing while the admin has the "
        "matching switch OFF (Settings -> Attendance -> Working Hours). A missed or restarted run is caught up by the next one."
    )

    def handle(self, *args, **options):
        lunches, days = attendance.run_automation()
        self.stdout.write(self.style.SUCCESS(
            f"Auto-ended {days} attendance record(s). Auto-ended {lunches} lunch break(s)."))
