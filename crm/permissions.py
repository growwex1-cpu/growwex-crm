"""
The CRM's permission catalogue and its default roles. PURE DATA: no model imports, so models.py, migrations,
the auth backend and templates can all import it safely.

How authorization works (see docs/roles_and_permissions.md):

* Every permission below is a real Django ``auth.Permission`` row attached to the unmanaged ``crm.AccessControl``
  model (``Meta.permissions`` is generated from CATALOG, so this file is the single source of truth).
* A ``crm.Role`` wraps a Django ``auth.Group`` that holds the role's permissions. A staff member has ONE role
  (``StaffProfile.crm_role``).
* ``crm.backends.RolePermissionBackend`` plugs this into Django's normal ``user.has_perm("crm.<codename>")`` and the
  ``{{ perms.crm.<codename> }}`` template variable. Django superusers (Super Admin) pass every check.
* ``StaffProfile.role == "admin"`` (the original admin flag, kept so nothing existing breaks) is "admin level": it
  implies every permission in this catalogue.

Only actions that exist in the application are listed. There is no "team" model in the CRM, so there is no
team-level scope: record scope is "assigned to me" versus "all" (the *_view / *_view_all and *_edit / *_edit_all
pairs).
"""
from collections import OrderedDict, namedtuple

Perm = namedtuple("Perm", "code module action label help critical")


def _p(code, module, action, label, help_text, critical=False):
    return Perm(code, module, action, label, help_text, critical)


MODULE_LABELS = OrderedDict([
    ("dashboard", "Dashboard & analytics"),
    ("leads", "Leads"),
    ("contacts", "Contacts & segments"),
    ("followups", "Follow-ups"),
    ("calling", "Calling & call logs"),
    ("staff", "Staff"),
    ("attendance", "Attendance & holidays"),
    ("imports", "Import"),
    ("settings", "Settings & administration"),
    ("roles", "Roles & permissions"),
    ("engage", "Engage AI"),
])

CATALOG = [
    _p("analytics_view", "dashboard", "view", "View analytics and reports",
       "Staff performance, document analytics and the Reports page. (The dashboard itself is shown to everyone, "
       "limited to the records they may see.)"),

    _p("leads_view", "leads", "view", "View leads assigned to them", "Lead lists and lead pages, for leads assigned to the person."),
    _p("leads_view_all", "leads", "view", "View ALL leads", "Every lead in the CRM, not just their own. Also gives the All Leads page."),
    _p("leads_create", "leads", "create", "Create leads", "Add New Lead and Convert Contact to Lead."),
    _p("leads_edit", "leads", "edit", "Edit leads assigned to them",
       "Edit, change status, checklist, call log and follow-ups on leads they own."),
    _p("leads_edit_all", "leads", "edit", "Edit ANY lead", "Edit leads owned by other staff.", True),
    _p("leads_delete", "leads", "delete", "Delete leads they referred", "Permanent delete of leads the person referred."),
    _p("leads_delete_all", "leads", "delete", "Delete ANY lead", "Permanent delete of any lead.", True),
    _p("leads_assign", "leads", "assign", "Assign / transfer leads", "Transfer and (bulk) assign leads. Limited to leads they own unless they can also edit ANY lead."),
    _p("leads_export", "leads", "export", "Export leads", "Download leads as CSV / Excel (only the leads they can see)."),

    _p("contacts_view", "contacts", "view", "View contacts assigned to them", "Contact lists and pages, for contacts assigned to the person."),
    _p("contacts_view_all", "contacts", "view", "View ALL contacts", "Every contact in the CRM, not just their own."),
    _p("contacts_create", "contacts", "create", "Create contacts", "Add Contact."),
    _p("contacts_edit", "contacts", "edit", "Edit contacts assigned to them", "Edit, status, call log and follow-ups on contacts they own."),
    _p("contacts_edit_all", "contacts", "edit", "Edit ANY contact", "Edit contacts owned by other staff.", True),
    _p("contacts_delete", "contacts", "delete", "Delete contacts they referred", "Permanent delete of contacts the person referred."),
    _p("contacts_delete_all", "contacts", "delete", "Delete ANY contact", "Permanent delete of any contact.", True),
    _p("contacts_assign", "contacts", "assign", "Assign / transfer contacts", "Transfer and (bulk) assign contacts. Limited to contacts they own unless they can also edit ANY contact."),
    _p("contacts_export", "contacts", "export", "Export contacts", "Download contacts as CSV / Excel (only the contacts they can see)."),
    _p("segments_manage", "contacts", "manage", "Manage segments", "Create, edit and delete segments and change their members."),

    _p("followups_view", "followups", "view", "View the Follow-ups page", "The Follow-ups page (still limited to records they may see)."),
    _p("followups_complete", "followups", "edit", "Mark follow-ups done", "Mark Done on follow-ups of records they may edit."),

    _p("calling_view", "calling", "view", "View their own call logs", "Calling dashboard limited to their own calls."),
    _p("calling_view_all", "calling", "view", "View ALL staff call logs", "Calling dashboard and call logs of every staff member."),
    _p("calling_devices_manage", "calling", "manage", "Manage calling devices", "Pair, enable/disable and remove Android calling devices.", True),
    _p("calling_numbers_manage", "calling", "manage", "Manage privileged numbers", "Add and enable/disable privileged phone numbers."),

    _p("staff_view", "staff", "view", "View staff", "Staff list and staff profile pages."),
    _p("staff_create", "staff", "create", "Create staff accounts", "Add staff accounts (new accounts get the role chosen, limited by 'Assign roles')."),
    _p("staff_edit", "staff", "edit", "Edit / activate / deactivate staff", "Edit staff details and switch accounts on or off."),
    _p("staff_credentials", "staff", "manage", "Manage staff usernames, verified e-mails and password resets",
       "Change a staff member's username and e-mail address, mark an e-mail verified, send a verification or "
       "password-reset e-mail and set a new password. Cannot touch Super Admin accounts or accounts with more "
       "management power than the person holds.", True),
    _p("staff_delete", "staff", "delete", "Remove / delete staff", "Reassign, deactivate or permanently delete staff accounts.", True),
    _p("staff_assign_role", "staff", "manage", "Assign roles to staff", "Choose or change a staff member's role. Only roles no more powerful than their own can be assigned.", True),

    _p("attendance_view_all", "attendance", "view", "View staff attendance and activity", "Staff Attendance report and the Staff Activity board."),
    _p("attendance_review", "attendance", "approve", "Review attendance flags (approve/reject)", "Approve or reject flagged attendance events."),
    _p("attendance_correct", "attendance", "edit", "Correct attendance records", "Correct a staff attendance record.", True),
    _p("attendance_manage", "attendance", "manage", "Manage attendance devices and overrides", "Attendance devices and starting a day on someone's behalf.", True),
    _p("attendance_export", "attendance", "export", "Export attendance", "Download the staff attendance report."),
    _p("holidays_manage", "attendance", "manage", "Manage holidays", "Create, edit, switch and delete holidays."),

    _p("import_manage", "imports", "import", "Import data", "Upload, map, validate and run spreadsheet imports and review duplicates."),
    _p("import_undo", "imports", "delete", "Undo imports", "Undo a finished import (removes the records it created).", True),

    _p("settings_manage", "settings", "manage", "Change settings", "All Settings sections and the Document Checklist manager.", True),
    _p("requirements_manage", "settings", "manage", "Manage lead requirements and form fields",
       "Settings > Requirements: add, rename, re-order, enable or disable requirement categories, requirements, "
       "their conditional fields and the Google Sheet tab each category writes to.", True),
    _p("audit_view", "settings", "view", "View the audit log", "Read the audit log."),

    _p("roles_view", "roles", "view", "View roles", "Roles list and each role's permissions."),
    _p("roles_manage", "roles", "manage", "Create / edit roles and permissions", "Create custom roles and choose their permissions. Can only grant permissions they hold themselves.", True),

    _p("engage_view", "engage", "view", "Open the Engage AI workspace",
       "Enter the Growwex Engage AI workspace (WhatsApp, Email, AI Studio and Automation areas as they are released). "
       "Not granted to any existing role automatically; an admin must tick it."),
    _p("engage_manage", "engage", "manage", "Manage Engage AI settings, integrations and credentials",
       "Engage AI Settings, Integrations, API credentials and workspace-level configuration.", True),
]

BY_CODE = OrderedDict((p.code, p) for p in CATALOG)
ALL_CODES = frozenset(BY_CODE)
CRITICAL_CODES = frozenset(p.code for p in CATALOG if p.critical)
# "Management-level" permissions: the ones that control accounts, roles, settings, attendance administration and imports.
# Escalation rules compare THESE (see rbac.can_manage_user / can_assign_role): you can't manage an account, or hand out
# a role, that holds a management permission you don't hold yourself. Everyday data permissions (leads, contacts,
# follow-ups, calling) can be delegated by anyone holding "Assign roles".
MANAGEMENT_CODES = frozenset(
    p.code for p in CATALOG
    if p.module in ("staff", "roles", "settings", "attendance", "imports")
    or p.code in ("calling_devices_manage", "calling_numbers_manage", "engage_manage"))

# An unusually broad grant: warn (and require an explicit tick) at this many permissions or any critical one.
BROAD_THRESHOLD = 18

PERMISSION_TUPLES = [(p.code, p.label) for p in CATALOG]  # -> AccessControl.Meta.permissions

ACTION_LABELS = OrderedDict([
    ("view", "View"), ("create", "Create"), ("edit", "Edit"), ("delete", "Delete"), ("assign", "Assign"),
    ("export", "Export"), ("import", "Import"), ("approve", "Approve / reject"), ("manage", "Manage"),
])

# Group slug of every role: "crm-role:<key>" (Django group names are unique and capped at 150 chars).
GROUP_PREFIX = "crm-role:"

SUPER_ADMIN = "super_admin"
ADMIN = "admin"
LEGACY_STAFF_KEY = "sales_executive"  # what the original "staff" role maps to (identical abilities)

_SALES = [
    "leads_view", "leads_create", "leads_edit", "leads_delete",
    "contacts_view", "contacts_create", "contacts_edit", "contacts_delete",
    "followups_view", "followups_complete", "calling_view",
]

# key -> definition. Super Admin / Admin are "admin level": they hold EVERY permission implicitly and are locked
# (not editable, not deletable). The rest are least-privilege starting points an admin may keep, edit or deactivate.
DEFAULT_ROLES = OrderedDict([
    (SUPER_ADMIN, dict(
        name="Super Admin", admin_level=True,
        description="Full control, including other admins and role management. Held by Django superusers; "
                    "it can only be granted or removed by another Super Admin.", perms=[])),
    (ADMIN, dict(
        name="Admin", admin_level=True,
        description="Every CRM permission (the original Admin role). Cannot touch Super Admin accounts.", perms=[])),
    ("manager", dict(
        name="Manager", admin_level=False,
        description="Sees and manages all leads and contacts, assigns work, exports and reads team analytics. "
                    "No settings, imports or role management.",
        perms=["analytics_view", "leads_view", "leads_view_all", "leads_create", "leads_edit", "leads_edit_all", "leads_assign",
               "leads_export", "contacts_view", "contacts_view_all", "contacts_create", "contacts_edit", "contacts_edit_all",
               "contacts_assign", "contacts_export", "followups_view", "followups_complete", "calling_view", "calling_view_all",
               "staff_view", "attendance_view_all"])),
    ("team_leader", dict(
        name="Team Leader", admin_level=False,
        description="Works their own leads and contacts, can see everyone's leads and contacts (read only) and transfer "
                    "the ones they own. The CRM has no team model, so 'team' scope is not available.",
        perms=["leads_view", "leads_view_all", "leads_create", "leads_edit", "leads_assign",
               "contacts_view", "contacts_view_all", "contacts_create", "contacts_edit", "contacts_assign",
               "followups_view", "followups_complete", "calling_view", "calling_view_all"])),
    (LEGACY_STAFF_KEY, dict(
        name="Sales Executive", admin_level=False,
        description="The original 'Staff' role: works the leads and contacts assigned to them. Honours the "
                    "'staff can transfer / export' switches in Settings.",
        perms=_SALES)),
    ("telecaller", dict(
        name="Telecaller", admin_level=False,
        description="Calls and follows up on records assigned to them. Cannot create, delete, transfer or export.",
        perms=["leads_view", "leads_edit", "contacts_view", "contacts_edit", "followups_view", "followups_complete", "calling_view"])),
    ("operations_executive", dict(
        name="Operations Executive", admin_level=False,
        description="Processes all leads (documents, status), runs imports and exports data. Cannot assign, delete or manage staff.",
        perms=["leads_view", "leads_view_all", "leads_edit", "leads_edit_all", "leads_export", "contacts_view", "contacts_view_all",
               "contacts_export", "segments_manage", "followups_view", "followups_complete", "import_manage"])),
    ("viewer", dict(
        name="Read Only / Viewer", admin_level=False,
        description="Can look at all leads, contacts and follow-ups and the analytics. Cannot change anything.",
        perms=["analytics_view", "leads_view", "leads_view_all", "contacts_view", "contacts_view_all", "followups_view", "calling_view"])),
])

assert ALL_CODES >= {c for d in DEFAULT_ROLES.values() for c in d["perms"]}, "default role references an unknown permission"


def full(code):
    """'crm.<codename>' as used by user.has_perm()."""
    return f"crm.{code}"


def grouped(selected=()):
    """
    Catalogue grouped for the role form / review / staff pages:
    [{key, label, perms: [{code, label, help, action, action_label, critical, checked}]}]
    """
    selected = set(selected)
    out = []
    for key, label in MODULE_LABELS.items():
        items = [dict(code=p.code, label=p.label, help=p.help, action=p.action,
                      action_label=ACTION_LABELS[p.action], critical=p.critical, checked=p.code in selected)
                 for p in CATALOG if p.module == key]
        out.append({"key": key, "label": label, "perms": items,
                    "selected": sum(1 for i in items if i["checked"]), "total": len(items)})
    return out


def is_broad(codes):
    codes = set(codes)
    return len(codes) >= BROAD_THRESHOLD or bool(codes & CRITICAL_CODES)
