# Roles & permissions: schema only (no data is read or changed here; see 0024 for the seed).
#
# * AccessControl: unmanaged (no table). It only exists so Django creates the auth.Permission rows below.
# * Role: a named permission set backed by a Django Group.
# * StaffProfile.crm_role: nullable, so every existing row stays valid and untouched.
#
# Reverse: drops the Role table and the column (no user, password or role flag is affected).

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('crm', '0022_call_sync_match_indexes'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='AccessControl',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ],
            options={
                'permissions': [('analytics_view', 'View analytics and reports'),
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
                ('audit_view', 'View the audit log'),
                ('roles_view', 'View roles'),
                ('roles_manage', 'Create / edit roles and permissions')],
                'managed': False,
                'default_permissions': (),
            },
        ),
        migrations.CreateModel(
            name='Role',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.SlugField(max_length=60, unique=True)),
                ('name', models.CharField(max_length=80, unique=True)),
                ('description', models.CharField(blank=True, max_length=300)),
                ('is_active', models.BooleanField(default=True)),
                ('is_system', models.BooleanField(default=False)),
                ('admin_level', models.BooleanField(default=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('group', models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='crm_role', to='auth.group')),
            ],
            options={
                'ordering': ['-is_system', 'name'],
            },
        ),
        migrations.AddField(
            model_name='staffprofile',
            name='crm_role',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='members', to='crm.role'),
        ),
    ]
