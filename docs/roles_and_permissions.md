# Roles & permissions

Implemented on Django's own `Group` / `Permission` framework. No second authorization system.

## How it fits together

* `crm/permissions.py` is the single catalogue (43 permissions). Each is a real `auth.Permission` attached to the
  unmanaged model `crm.AccessControl` (no table; it only exists so Django creates the permission rows).
* A `crm.Role` wraps one Django `Group` holding that role's permissions. A staff member has one role: `StaffProfile.crm_role`.
* `crm.backends.RolePermissionBackend` (added to `AUTHENTICATION_BACKENDS`, `ModelBackend` stays) makes
  `user.has_perm("crm.leads_export")` and `{% if perms.crm.leads_export %}` work. Django superusers (**Super Admin**) pass every check.
* `StaffProfile.role` (`admin`/`staff`) is kept as before and stays in step with the role (admin-level roles <-> `admin`), so every
  pre-existing admin check keeps working. `admin` implies every permission.
* Nothing is cached across requests: a revoked permission, a deactivated role or a deactivated account applies on the next request
  (the account is signed out).

## Role mapping for existing data (migration `0024_seed_default_roles`)

| Existing account | Becomes | Effect |
|---|---|---|
| Django superuser | Super Admin | unchanged (already everything) |
| `role = admin` | Admin | every permission, as before |
| `role = staff` | Sales Executive | exactly the old staff abilities |

Nobody is promoted. Staff created later start as Sales Executive; only a Django superuser starts as Super Admin.
The Settings switches *staff can transfer / export* keep working, for Sales Executives only (never for any other role).

## Default roles (suggested; editable except Super Admin / Admin)

| Role | Purpose | Permissions |
|---|---|---|
| Super Admin (`super_admin`) | Full control, including other admins and role management. Held by Django superusers; it can only be granted or removed by another Super Admin. | every permission |
| Admin (`admin`) | Every CRM permission (the original Admin role). Cannot touch Super Admin accounts. | every permission |
| Manager (`manager`) | Sees and manages all leads and contacts, assigns work, exports and reads team analytics. No settings, imports or role management. | `analytics_view`, `leads_view`, `leads_view_all`, `leads_create`, `leads_edit`, `leads_edit_all`, `leads_assign`, `leads_export`, `contacts_view`, `contacts_view_all`, `contacts_create`, `contacts_edit`, `contacts_edit_all`, `contacts_assign`, `contacts_export`, `followups_view`, `followups_complete`, `calling_view`, `calling_view_all`, `staff_view`, `attendance_view_all` |
| Team Leader (`team_leader`) | Works their own leads and contacts, can see everyone's leads and contacts (read only) and transfer the ones they own. The CRM has no team model, so 'team' scope is not available. | `leads_view`, `leads_view_all`, `leads_create`, `leads_edit`, `leads_assign`, `contacts_view`, `contacts_view_all`, `contacts_create`, `contacts_edit`, `contacts_assign`, `followups_view`, `followups_complete`, `calling_view`, `calling_view_all` |
| Sales Executive (`sales_executive`) | The original 'Staff' role: works the leads and contacts assigned to them. Honours the 'staff can transfer / export' switches in Settings. | `leads_view`, `leads_create`, `leads_edit`, `leads_delete`, `contacts_view`, `contacts_create`, `contacts_edit`, `contacts_delete`, `followups_view`, `followups_complete`, `calling_view` |
| Telecaller (`telecaller`) | Calls and follows up on records assigned to them. Cannot create, delete, transfer or export. | `leads_view`, `leads_edit`, `contacts_view`, `contacts_edit`, `followups_view`, `followups_complete`, `calling_view` |
| Operations Executive (`operations_executive`) | Processes all leads (documents, status), runs imports and exports data. Cannot assign, delete or manage staff. | `leads_view`, `leads_view_all`, `leads_edit`, `leads_edit_all`, `leads_export`, `contacts_view`, `contacts_view_all`, `contacts_export`, `segments_manage`, `followups_view`, `followups_complete`, `import_manage` |
| Read Only / Viewer (`viewer`) | Can look at all leads, contacts and follow-ups and the analytics. Cannot change anything. | `analytics_view`, `leads_view`, `leads_view_all`, `contacts_view`, `contacts_view_all`, `followups_view`, `calling_view` |

Existing roles are never overwritten: `ensure_default_roles()` only creates missing ones.

## Permission catalogue

**Dashboard & analytics**

| Permission | Action | What it allows |
|---|---|---|
| `analytics_view` | View | View analytics and reports. Staff performance, document analytics and the Reports page. (The dashboard itself is shown to everyone, limited to the records they may see.) |

**Leads**

| Permission | Action | What it allows |
|---|---|---|
| `leads_view` | View | View leads assigned to them. Lead lists and lead pages, for leads assigned to the person. |
| `leads_view_all` | View | View ALL leads. Every lead in the CRM, not just their own. Also gives the All Leads page. |
| `leads_create` | Create | Create leads. Add New Lead and Convert Contact to Lead. |
| `leads_edit` | Edit | Edit leads assigned to them. Edit, change status, checklist, call log and follow-ups on leads they own. |
| `leads_edit_all` (sensitive) | Edit | Edit ANY lead. Edit leads owned by other staff. |
| `leads_delete` | Delete | Delete leads they referred. Permanent delete of leads the person referred. |
| `leads_delete_all` (sensitive) | Delete | Delete ANY lead. Permanent delete of any lead. |
| `leads_assign` | Assign | Assign / transfer leads. Transfer and (bulk) assign leads. Limited to leads they own unless they can also edit ANY lead. |
| `leads_export` | Export | Export leads. Download leads as CSV / Excel (only the leads they can see). |

**Contacts & segments**

| Permission | Action | What it allows |
|---|---|---|
| `contacts_view` | View | View contacts assigned to them. Contact lists and pages, for contacts assigned to the person. |
| `contacts_view_all` | View | View ALL contacts. Every contact in the CRM, not just their own. |
| `contacts_create` | Create | Create contacts. Add Contact. |
| `contacts_edit` | Edit | Edit contacts assigned to them. Edit, status, call log and follow-ups on contacts they own. |
| `contacts_edit_all` (sensitive) | Edit | Edit ANY contact. Edit contacts owned by other staff. |
| `contacts_delete` | Delete | Delete contacts they referred. Permanent delete of contacts the person referred. |
| `contacts_delete_all` (sensitive) | Delete | Delete ANY contact. Permanent delete of any contact. |
| `contacts_assign` | Assign | Assign / transfer contacts. Transfer and (bulk) assign contacts. Limited to contacts they own unless they can also edit ANY contact. |
| `contacts_export` | Export | Export contacts. Download contacts as CSV / Excel (only the contacts they can see). |
| `segments_manage` | Manage | Manage segments. Create, edit and delete segments and change their members. |

**Follow-ups**

| Permission | Action | What it allows |
|---|---|---|
| `followups_view` | View | View the Follow-ups page. The Follow-ups page (still limited to records they may see). |
| `followups_complete` | Edit | Mark follow-ups done. Mark Done on follow-ups of records they may edit. |

**Calling & call logs**

| Permission | Action | What it allows |
|---|---|---|
| `calling_view` | View | View their own call logs. Calling dashboard limited to their own calls. |
| `calling_view_all` | View | View ALL staff call logs. Calling dashboard and call logs of every staff member. |
| `calling_devices_manage` (sensitive) | Manage | Manage calling devices. Pair, enable/disable and remove Android calling devices. |
| `calling_numbers_manage` | Manage | Manage privileged numbers. Add and enable/disable privileged phone numbers. |

**Staff**

| Permission | Action | What it allows |
|---|---|---|
| `staff_view` | View | View staff. Staff list and staff profile pages. |
| `staff_create` | Create | Create staff accounts. Add staff accounts (new accounts get the role chosen, limited by 'Assign roles'). |
| `staff_edit` | Edit | Edit / activate / deactivate staff. Edit staff details and switch accounts on or off. |
| `staff_delete` (sensitive) | Delete | Remove / delete staff. Reassign, deactivate or permanently delete staff accounts. |
| `staff_assign_role` (sensitive) | Manage | Assign roles to staff. Choose or change a staff member's role. Only roles no more powerful than their own can be assigned. |

**Attendance & holidays**

| Permission | Action | What it allows |
|---|---|---|
| `attendance_view_all` | View | View staff attendance and activity. Staff Attendance report and the Staff Activity board. |
| `attendance_review` | Approve / reject | Review attendance flags (approve/reject). Approve or reject flagged attendance events. |
| `attendance_correct` (sensitive) | Edit | Correct attendance records. Correct a staff attendance record. |
| `attendance_manage` (sensitive) | Manage | Manage attendance devices and overrides. Attendance devices and starting a day on someone's behalf. |
| `attendance_export` | Export | Export attendance. Download the staff attendance report. |
| `holidays_manage` | Manage | Manage holidays. Create, edit, switch and delete holidays. |

**Import**

| Permission | Action | What it allows |
|---|---|---|
| `import_manage` | Import | Import data. Upload, map, validate and run spreadsheet imports and review duplicates. |
| `import_undo` (sensitive) | Delete | Undo imports. Undo a finished import (removes the records it created). |

**Settings & administration**

| Permission | Action | What it allows |
|---|---|---|
| `settings_manage` (sensitive) | Manage | Change settings. All Settings sections and the Document Checklist manager. |
| `audit_view` | View | View the audit log. Read the audit log. |

**Roles & permissions**

| Permission | Action | What it allows |
|---|---|---|
| `roles_view` | View | View roles. Roles list and each role's permissions. |
| `roles_manage` (sensitive) | Manage | Create / edit roles and permissions. Create custom roles and choose their permissions. Can only grant permissions they hold themselves. |

There is no team model in the CRM, so record scope is *assigned to me* versus *all* (`*_view`/`*_view_all`, `*_edit`/`*_edit_all`).

## Enforcement (server side)

* Views: `@permission_required(...)` (any-of by default) -> 403 via the project's normal handling; anonymous -> login; deactivated account
  **or deactivated role** -> signed out.
* Objects: `access.visible_*` / `can_edit_*` / `can_delete_*` / `can_transfer_lead` decide per record (not-visible records are 404).
* Exports: per module (`leads_export`, `contacts_export`); output is limited to visible records.
* Bulk actions: per action (`access.can_bulk`), checked when requested **and again when the background job runs**; without
  `*_edit_all` only records the user owns are ever touched.
* Settings sections need `settings_manage`; follow-up completion needs `followups_complete`.
* Not user-session endpoints and unchanged: the n8n/API-key lead endpoint and the calling-device token API.

## Privilege-escalation rules

* Only a Super Admin can create, edit, deactivate, delete or demote a Super Admin; only a Super Admin can grant the role.
* The last active Super Admin can't be demoted, deactivated or deleted.
* Nobody can change their own role, status or admin flag (no self-promotion).
* Without `staff_assign_role` the role dropdown is fixed (and a crafted POST is ignored).
* A role can only be assigned by someone who holds every *management* permission it contains (staff, roles, settings, attendance admin,
  imports); ordinary data permissions can be delegated by anyone with "Assign roles".
* You can't edit/deactivate/delete an account that holds management permissions you lack (editing an email + password reset is takeover).
* A role editor can only grant permissions they hold themselves, and can't edit a role more powerful than themselves.
* Admin-level roles can't be edited or deleted; shipped roles can't be deleted or renamed; a role in use can't be deactivated or deleted.
* A broad set (>= 18 permissions or any sensitive one) needs an explicit confirmation on the review screen.

## Bootstrapping a Super Admin

`createsuperuser` / `create_initial_superuser` (server shell) create Django superusers, i.e. Super Admins. For an existing account:

    python manage.py promote_super_admin <username-or-email> --confirm

It refuses inactive accounts, requires `--confirm`, and writes an audit entry. Migrations never create or promote anybody.

## Migrations

* `0023_roles_and_permissions` - schema only (`AccessControl`, `Role`, nullable `StaffProfile.crm_role`).
* `0024_seed_default_roles` - data; idempotent; reverse unlinks everyone (flags untouched) and removes the seeded roles/permissions.
* After `migrate`/`flush` a `post_migrate` hook re-creates any missing shipped role.
