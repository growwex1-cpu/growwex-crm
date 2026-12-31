"""
Role-based access control on top of Django's Group / Permission framework.

Everything that decides "what may this account do?" and "who may change that?" lives here, so the views, forms,
auth backend and tests all use one set of rules:

* ``effective_codenames(user)``       permission codenames the account holds right now (never cached across requests,
                                      so a revoked permission or a deactivated role takes effect on the next request).
* ``can_manage_user(actor, target)``  nobody can edit, deactivate or remove an account that outranks them.
* ``can_assign_role`` / ``assignable_roles``  a role can only be handed out by someone who already holds every
                                      permission in it; Super Admin can only be handed out by a Super Admin.
* ``save_role`` / ``assign_role``     the audited writes.
"""
import re

from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils.text import slugify

from . import permissions as catalog
from .models import AccessControl, Role, StaffProfile
from .services import LastAdminError
from . import super_admin_guard as guard


class RoleError(Exception):
    """A role / assignment change that is refused. The message is safe to show to the user."""


# ------------------------------------------------------------------ effective permissions
def _profile(user):
    return getattr(user, "staff_profile", None)  # RelatedObjectDoesNotExist is an AttributeError


def resolve_role(profile):
    """
    The Role that governs this staff profile (cached on the instance, i.e. for one request):
    its own ``crm_role``; or, if none has been assigned yet, the system role the old two-value flag maps to
    (Sales Executive for "staff"). None for an un-assigned admin (admin level implies everything anyway).
    """
    if hasattr(profile, "_crm_resolved_role"):
        return profile._crm_resolved_role
    role = profile.crm_role
    if profile.role == StaffProfile.ROLE_ADMIN:
        # The original admin flag is authoritative: an admin with no / a non-admin-level role is the Admin role.
        if role is None or not role.admin_level:
            role = Role.objects.filter(key=catalog.ADMIN).first() or role
    elif role is None:
        role = Role.objects.filter(key=catalog.LEGACY_STAFF_KEY).first()
    profile._crm_resolved_role = role
    return role


def group_codes(role):
    """The permission codenames stored on the role's group (restricted to this catalogue)."""
    if role is None or role.group_id is None:
        return frozenset()
    codes = Permission.objects.filter(
        group=role.group_id, content_type__app_label="crm", content_type__model="accesscontrol",
    ).values_list("codename", flat=True)
    return frozenset(codes) & catalog.ALL_CODES


def role_codes(role):
    """Permissions a role grants: everything for admin-level roles, otherwise what its group holds."""
    return catalog.ALL_CODES if role.admin_level else group_codes(role)


def effective_codenames(user):
    if not (getattr(user, "is_authenticated", False) and user.is_active):
        return frozenset()
    if user.is_superuser:
        return catalog.ALL_CODES
    profile = _profile(user)
    if profile is None or not profile.is_account_active:
        return frozenset()
    if profile.role == StaffProfile.ROLE_ADMIN:  # the original admin flag: every permission, as before
        return catalog.ALL_CODES
    role = resolve_role(profile)
    if role is None:  # role table not seeded (fresh test DB / flushed): the shipped Sales Executive defaults
        return frozenset(catalog.DEFAULT_ROLES[catalog.LEGACY_STAFF_KEY]["perms"])
    if not role.is_active or role.admin_level:  # inactive role = no access; admin-level role on a non-admin flag = fail closed
        return frozenset()
    return group_codes(role)


def role_blocked(user):
    """True when the account's role has been deactivated (the account is then signed out, like a deactivated account)."""
    if user.is_superuser:
        return False
    profile = _profile(user)
    if profile is None or profile.role == StaffProfile.ROLE_ADMIN:
        return False
    role = resolve_role(profile)
    return bool(role is not None and not role.is_active)


def role_key(user):
    profile = _profile(user)
    if profile is None:
        return ""
    if user.is_superuser:
        return catalog.SUPER_ADMIN
    role = resolve_role(profile)
    if role is not None:
        return role.key
    return catalog.ADMIN if profile.role == StaffProfile.ROLE_ADMIN else catalog.LEGACY_STAFF_KEY


def display_role(user):
    profile = _profile(user)
    if profile is None:
        return ""
    if user.is_superuser:
        return catalog.DEFAULT_ROLES[catalog.SUPER_ADMIN]["name"]
    role = resolve_role(profile)
    if role is not None:
        return role.name
    return "Admin" if profile.role == StaffProfile.ROLE_ADMIN else "Sales Executive"


# ------------------------------------------------------------------ who outranks whom
def can_manage_user(actor, target):
    """
    May ``actor`` edit / deactivate / remove ``target``? A Super Admin account can only be touched by a Super Admin,
    and nobody can touch an account holding MANAGEMENT permissions (staff, roles, settings, attendance admin, imports)
    they do not hold themselves: editing someone's email and resetting their password is an account takeover, so
    a Manager cannot edit an Admin, and a role that can't manage roles can't edit someone who can.
    """
    if target.is_superuser:
        return bool(actor.is_superuser)
    if actor.is_superuser:
        return True
    return (effective_codenames(target) & catalog.MANAGEMENT_CODES) <= effective_codenames(actor)


def can_assign_role(actor, role):
    if not role.is_active:
        return False
    if role.key == catalog.SUPER_ADMIN and guard.exclusive_enabled():
        return False        # exactly one Super Admin: nobody, not even the owner, can hand the role to someone else
    if actor.is_superuser:
        return True
    if role.key == catalog.SUPER_ADMIN:
        return False
    return (role_codes(role) & catalog.MANAGEMENT_CODES) <= effective_codenames(actor)


def assignable_roles(actor):
    """Active roles ``actor`` may give to someone (empty without the 'Assign roles' permission)."""
    if not (actor.is_superuser or "staff_assign_role" in effective_codenames(actor)):
        return []
    mine = effective_codenames(actor)
    out = []
    for role in Role.objects.filter(is_active=True).order_by("-is_system", "name"):
        if role.key == catalog.SUPER_ADMIN and guard.exclusive_enabled():
            continue        # never offered in any role dropdown
        if actor.is_superuser or (role.key != catalog.SUPER_ADMIN and (role_codes(role) & catalog.MANAGEMENT_CODES) <= mine):
            out.append(role)
    return out


def can_edit_role(actor, role):
    """Locked (admin-level) roles are never editable; otherwise only a role no more powerful than the editor."""
    if role.locked:
        return False
    return actor.is_superuser or role_codes(role) <= effective_codenames(actor)


# ------------------------------------------------------------------ role writes
def _ensure_permission_rows(codes):
    ct = ContentType.objects.get_for_model(AccessControl)
    rows = []
    for code in codes:
        perm, _ = Permission.objects.get_or_create(content_type=ct, codename=code, defaults={"name": catalog.BY_CODE[code].label[:255]})
        rows.append(perm)
    return rows


def clean_codes(actor, raw_codes):
    """Validate a submitted permission list. Returns a sorted list; raises RoleError on unknown or un-grantable codes."""
    codes = sorted(set(raw_codes))
    unknown = [c for c in codes if c not in catalog.ALL_CODES]
    if unknown:
        raise RoleError("Unknown permission in the request.")
    mine = effective_codenames(actor)
    over = [catalog.BY_CODE[c].label for c in codes if c not in mine]
    if over:
        raise RoleError("You can only grant permissions you hold yourself. Not allowed: " + "; ".join(over) + ".")
    return codes


def _unique_key(name):
    base = "custom-" + (slugify(name) or "role")
    key, n = base[:55], 2
    while Role.objects.filter(key=key).exists():
        key = f"{base[:50]}-{n}"
        n += 1
    return key


def validate_role(actor, role, *, name, is_active, codes):
    """
    Every server-side rule for creating / editing a role, WITHOUT writing anything (the review screen uses it too).
    Returns (clean_name, clean_codes, before_codes); raises RoleError.
    """
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise RoleError("Give the role a name (up to 80 characters).")
    if Role.objects.filter(name__iexact=name).exclude(pk=getattr(role, "pk", None)).exists():
        raise RoleError("A role with that name already exists.")
    codes = clean_codes(actor, codes)
    before = frozenset()
    if role is not None:
        if role.locked:
            raise RoleError("This role is protected and can't be changed.")
        if not can_edit_role(actor, role):
            raise RoleError("This role has permissions you don't hold, so you can't change it.")
        before = role_codes(role)
        if role.is_system:
            name = role.name  # shipped role names are fixed (other code relies on them)
        if not is_active and role.members.exists():
            raise RoleError("Staff still have this role. Move them to another role before deactivating it.")
    return name, codes, before


@transaction.atomic
def save_role(actor, role, *, name, description, is_active, codes):
    """Create (role=None) or update a role and its group's permissions, after validate_role. Returns (role, added, removed)."""
    if guard.exclusive_enabled() and re.sub(r"[^a-z]", "", str(name or "").lower()) == "superadmin" and (role is None or role.key != catalog.SUPER_ADMIN):
        raise RoleError("That role name is reserved.")      # no look-alike "Super Admin" roles
    name, codes, before = validate_role(actor, role, name=name, is_active=is_active, codes=codes)
    if role is None:
        key = _unique_key(name)
        group = Group.objects.create(name=_group_name(key))
        role = Role.objects.create(key=key, name=name, description=(description or "")[:300], is_active=bool(is_active),
                                   group=group, created_by=actor)
        created = True
    else:
        role.name, role.description, role.is_active = name, (description or "")[:300], bool(is_active)
        if role.group_id is None:
            role.group = Group.objects.create(name=_group_name(role.key))
        role.save()
        created = False
    role.group.permissions.set(_ensure_permission_rows(codes))
    added, removed = sorted(set(codes) - before), sorted(before - set(codes))
    from . import services
    services.log_audit(actor, "role_created" if created else "role_updated",
                       f"Role {'created' if created else 'updated'}: {role.name}",
                       {"role": role.name, "permissions": len(codes), "added": added, "removed": removed, "active": role.is_active},
                       "role", role.pk)
    return role, added, removed


@transaction.atomic
def set_role_active(actor, role, active):
    if role.locked:
        raise RoleError("This role is protected and can't be changed.")
    if not can_edit_role(actor, role):
        raise RoleError("This role has permissions you don't hold, so you can't change it.")
    if not active and role.members.exists():
        raise RoleError("Staff still have this role. Move them to another role before deactivating it.")
    role.is_active = bool(active)
    role.save(update_fields=["is_active", "updated_at"])
    from . import services
    services.log_audit(actor, "role_updated", f"Role {'activated' if active else 'deactivated'}: {role.name}",
                       {"role": role.name, "active": role.is_active}, "role", role.pk)


@transaction.atomic
def delete_role(actor, role):
    if role.is_system:
        raise RoleError("Shipped roles can't be deleted. Deactivate them instead.")
    if role.members.exists():
        raise RoleError("Staff still have this role. Move them to another role first.")
    if not can_edit_role(actor, role):
        raise RoleError("This role has permissions you don't hold, so you can't delete it.")
    name, pk, group = role.name, role.pk, role.group
    role.delete()
    if group is not None:
        group.delete()
    from . import services
    services.log_audit(actor, "role_deleted", f"Role deleted: {name}", {"role": name}, "role", pk)


# ------------------------------------------------------------------ assignment
class LastSuperAdminError(RoleError, LastAdminError):
    """Also a LastAdminError, so every existing 'last admin' handler refuses it too."""


def assert_super_admin_survives(target, *, still_super, new_status=None):
    """Refuse a change that would leave the CRM without any active Super Admin. Call inside transaction.atomic()."""
    if not target.is_superuser:
        return
    status = new_status if new_status is not None else target.staff_profile.status
    if still_super and status == StaffProfile.STATUS_ACTIVE:
        return
    others = list(User.objects.select_for_update().filter(
        is_superuser=True, is_active=True, staff_profile__status=StaffProfile.STATUS_ACTIVE
    ).exclude(pk=target.pk).values_list("pk", flat=True))
    if not others:
        raise LastSuperAdminError("This is the last active Super Admin: make another Super Admin first.")


def apply_role(target, role):
    """
    Put ``target`` on ``role`` (caller has already authorised it): keeps the original admin/staff flag in step,
    and grants / removes Django superuser status ONLY for the Super Admin role. Caller saves nothing else.
    """
    guard.check_role_change(target, role)      # raises SuperAdminProtected BEFORE anything is written
    profile = target.staff_profile
    profile.crm_role = role
    profile.role = StaffProfile.ROLE_ADMIN if role.admin_level else StaffProfile.ROLE_STAFF
    profile.save()
    is_super = role.key == catalog.SUPER_ADMIN
    if target.is_superuser != is_super:
        target.is_superuser = is_super
        target.is_staff = is_super  # Django admin site access follows Super Admin
        target.save(update_fields=["is_superuser", "is_staff"])
    if hasattr(profile, "_crm_resolved_role"):
        del profile._crm_resolved_role


def role_for_choice(choice):
    """Map a submitted role value (a role key, or the legacy 'staff') to a Role row (or None)."""
    key = catalog.LEGACY_STAFF_KEY if choice == "staff" else choice
    return Role.objects.filter(key=key).first()


# ------------------------------------------------------------------ default roles
def _group_name(key):
    """Django Group name for a role. Growwex keeps its existing ``crm-role:<key>`` names (nothing is renamed); every other
    organisation gets ``org<ID>:crm-role:<key>`` so two organisations can have a role with the same key (plan 2.2)."""
    from tenancy.context import get_current_org_id
    from tenancy.models import Organization

    org_id = get_current_org_id()
    if org_id is None or Organization.objects.filter(pk=org_id, slug="growwex").exists():
        return catalog.GROUP_PREFIX + key
    return f"org{org_id}:{catalog.GROUP_PREFIX}{key}"


@transaction.atomic
def ensure_default_roles(org=None):
    """
    Create any shipped role that does not exist yet (idempotent; run after migrate/flush). NEVER changes an existing
    role, so an admin's edits to a default role's permissions are kept. Does not touch any staff member.
    """
    from tenancy.context import get_current_org_id, organization_context

    if org is not None and get_current_org_id() != getattr(org, "pk", org):
        with organization_context(org):
            return ensure_default_roles()
    made = []
    for key, d in catalog.DEFAULT_ROLES.items():
        if Role.objects.filter(key=key).exists():
            continue
        group, _ = Group.objects.get_or_create(name=_group_name(key))
        role = Role.objects.create(key=key, name=d["name"], description=d["description"], is_system=True,
                                   admin_level=d["admin_level"], group=group)
        if d["perms"]:
            group.permissions.set(_ensure_permission_rows(d["perms"]))
        made.append(role)
    return made


def post_migrate_seed(sender, using=None, **kwargs):
    from django.db import connections

    conn = connections[using or "default"]
    if Role._meta.db_table not in conn.introspection.table_names():
        return  # crm's tables aren't migrated yet (e.g. `migrate auth`)
    from tenancy.context import platform_scope
    from tenancy.models import Organization

    if "tenancy_organization" not in conn.introspection.table_names():
        return
    with conn.cursor() as cur:   # mid-migration state (e.g. rolled back below the tenancy columns): nothing to seed yet
        if "organization_id" not in [c.name for c in conn.introspection.get_table_description(cur, Role._meta.db_table)]:
            return
    with platform_scope():
        orgs = list(Organization.objects.exclude(status="archived"))
    for org in orgs:                              # every organisation gets its own default roles; none -> nothing to seed yet
        ensure_default_roles(org)
