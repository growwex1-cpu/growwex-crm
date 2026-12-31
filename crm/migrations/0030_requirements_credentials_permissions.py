# Two new entries in the permission catalogue: requirements_manage and staff_credentials.
#
# Metadata only: AccessControl is unmanaged (no table), so this migration touches no table, no row and no user.
# The auth.Permission rows are created by Django's post_migrate step. No non-admin role is granted either permission
# here (admin-level roles hold every catalogue permission implicitly; any other role must be given them explicitly).
#
# Reverse: restores the previous options (the two Permission rows simply become unused).

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('crm', '0029_seed_requirements_backfill'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='accesscontrol',
            options={
                'managed': False,
                'default_permissions': (),
                'permissions': [
                    ('analytics_view', 'View analytics and reports'),
                    ('leads_view', 'View leads assigned to them'),
                    ('leads_view_all', 'View ALL leads'),
                    ('leads_create', 'Create leads'),
                    ('leads_edit', 'Edit leads assigned to them'),
                    ('leads_edit_all', 'Edit ANY lead'),
                    ('leads_delete', 'Delete leads they referred'),
                    ('leads_delete_all', 'Delete ANY lead'),
                    ('leads_assign', 'Assign / transfer leads'),
                    ('leads_export', 'Export leads'),
                    ('contacts_view', 'View contacts assigned to them'),
                    ('contacts_view_all', 'View ALL contacts'),
                    ('contacts_create', 'Create contacts'),
                    ('contacts_edit', 'Edit contacts assigned to them'),
                    ('contacts_edit_all', 'Edit ANY contact'),
                    ('contacts_delete', 'Delete contacts they referred'),
                    ('contacts_delete_all', 'Delete ANY contact'),
                    ('contacts_assign', 'Assign / transfer contacts'),
                    ('contacts_export', 'Export contacts'),
                    ('segments_manage', 'Manage segments'),
                    ('followups_view', 'View the Follow-ups page'),
                    ('followups_complete', 'Mark follow-ups done'),
                    ('calling_view', 'View their own call logs'),
                    ('calling_view_all', 'View ALL staff call logs'),
                    ('calling_devices_manage', 'Manage calling devices'),
                    ('calling_numbers_manage', 'Manage privileged numbers'),
                    ('staff_view', 'View staff'),
                    ('staff_create', 'Create staff accounts'),
                    ('staff_edit', 'Edit / activate / deactivate staff'),
                    ('staff_credentials', 'Manage staff usernames, verified e-mails and password resets'),
                    ('staff_delete', 'Remove / delete staff'),
                    ('staff_assign_role', 'Assign roles to staff'),
                    ('attendance_view_all', 'View staff attendance and activity'),
                    ('attendance_review', 'Review attendance flags (approve/reject)'),
                    ('attendance_correct', 'Correct attendance records'),
                    ('attendance_manage', 'Manage attendance devices and overrides'),
                    ('attendance_export', 'Export attendance'),
                    ('holidays_manage', 'Manage holidays'),
                    ('import_manage', 'Import data'),
                    ('import_undo', 'Undo imports'),
                    ('settings_manage', 'Change settings'),
                    ('requirements_manage', 'Manage lead requirements and form fields'),
                    ('audit_view', 'View the audit log'),
                    ('roles_view', 'View roles'),
                    ('roles_manage', 'Create / edit roles and permissions'),
                    ('engage_view', 'Open the Engage AI workspace'),
                    ('engage_manage', 'Manage Engage AI settings, integrations and credentials'),
                ],
            },
        ),
    ]
