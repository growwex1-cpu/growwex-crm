# Roles & permissions: DATA seed. Safe, idempotent and reversible.
#
# Forward:
#   1. creates the Permission rows for the catalogue (post_migrate would do it later; doing it here lets the
#      roles below reference them in the same run),
#   2. creates the eight default roles (each backed by a Django Group) - only roles that do not exist yet,
#      never touching an existing role's permissions,
#   3. links EXISTING staff to a role, preserving exactly what they can do today:
#        Django superuser  -> Super Admin   (already has every permission in Django)
#        role "admin"      -> Admin         (every permission, as before)
#        role "staff"      -> Sales Executive (the same abilities the old Staff role had)
#      Only rows with no role yet are touched. Nobody is promoted: an account becomes an admin level role only if it
#      already was an admin or a Django superuser. Passwords, users and history are never modified.
#
# Reverse: unlinks every staff member (crm_role -> NULL, their admin/staff flag is left as it is) and removes the
# seeded system roles, their groups and the catalogue's Permission rows.

from django.db import migrations

from crm import permissions as catalog


def seed(apps, schema_editor):
    db = schema_editor.connection.alias
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Permission = apps.get_model('auth', 'Permission')
    Group = apps.get_model('auth', 'Group')
    Role = apps.get_model('crm', 'Role')
    StaffProfile = apps.get_model('crm', 'StaffProfile')

    ct, _ = ContentType.objects.using(db).get_or_create(app_label='crm', model='accesscontrol')
    perm_rows = {}
    for code, label in catalog.PERMISSION_TUPLES:
        perm_rows[code], _ = Permission.objects.using(db).get_or_create(
            content_type=ct, codename=code, defaults={'name': label[:255]})

    roles = {}
    for key, d in catalog.DEFAULT_ROLES.items():
        group, _ = Group.objects.using(db).get_or_create(name=catalog.GROUP_PREFIX + key)
        role = Role.objects.using(db).filter(key=key).first()
        if role is None:
            role = Role.objects.using(db).create(
                key=key, name=d['name'], description=d['description'], is_system=True,
                admin_level=d['admin_level'], group=group)
            if d['perms']:
                group.permissions.set([perm_rows[c] for c in d['perms']])
        roles[key] = role

    profiles = StaffProfile.objects.using(db).filter(crm_role__isnull=True)
    profiles.filter(user__is_superuser=True).update(crm_role=roles[catalog.SUPER_ADMIN], role='admin')
    profiles.filter(role='admin').update(crm_role=roles[catalog.ADMIN])
    profiles.filter(role='staff').update(crm_role=roles[catalog.LEGACY_STAFF_KEY])


def unseed(apps, schema_editor):
    db = schema_editor.connection.alias
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Permission = apps.get_model('auth', 'Permission')
    Group = apps.get_model('auth', 'Group')
    Role = apps.get_model('crm', 'Role')
    StaffProfile = apps.get_model('crm', 'StaffProfile')

    StaffProfile.objects.using(db).update(crm_role=None)
    Role.objects.using(db).filter(is_system=True).delete()
    Group.objects.using(db).filter(name__startswith=catalog.GROUP_PREFIX, crm_role__isnull=True).delete()
    Permission.objects.using(db).filter(content_type__app_label='crm', content_type__model='accesscontrol').delete()
    ContentType.objects.using(db).filter(app_label='crm', model='accesscontrol').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
        ('contenttypes', '0002_remove_content_type_name'),
        ('crm', '0023_roles_and_permissions'),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
