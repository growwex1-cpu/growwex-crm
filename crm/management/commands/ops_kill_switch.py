"""
The kill switch for ALL autonomous behaviour of the reliability manager.

    python manage.py ops_kill_switch status
    python manage.py ops_kill_switch on  --reason "investigating"
    python manage.py ops_kill_switch off

ON: no automatic mitigation, no admission control / request deferral, no circuit breaking or retry budgeting, no automatic
policy changes, no background analysis. Measurement and the dashboard keep working, queued exports still run, nothing
is deleted. The switch is stored in the database, so it applies to every instance within a few seconds.
A deployment-level override exists too: set the environment variable OPS_KILL_SWITCH=1 (an admin cannot clear that one).
"""
from django.core.management.base import BaseCommand

from crm.ops import actions, shared
from tenancy.commands import platform_command


@platform_command
class Command(BaseCommand):
    help = "Show, enable or disable the autonomous-operations kill switch."

    def add_arguments(self, parser):
        parser.add_argument("state", choices=["status", "on", "off"])
        parser.add_argument("--reason", default="")

    def handle(self, *args, **opts):
        if opts["state"] != "status":
            actions.set_kill_switch(opts["state"] == "on", user=None, reason=opts["reason"] or "set from the command line")
            shared.reset_local()
        self.stdout.write("Kill switch: " + ("ON (autonomous behaviour is disabled)" if actions.kill_switch_on() else "off"))
