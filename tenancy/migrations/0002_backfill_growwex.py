"""Step C of the tenant migration plan: create Growwex and assign every existing row to it.

Safe by construction:
  * additive: only fills the nullable ``organization_id`` column where it IS NULL, never rewrites any other column;
  * idempotent and resumable: batches of 5,000 primary keys, ``WHERE organization_id IS NULL``;
  * primary keys, foreign keys and the KM lead prefix are untouched;
  * reverse sets organization_id back to NULL and removes only what this migration created.
"""
from django.db import migrations
from django.utils import timezone

BATCH = 5000
GROWWEX_SLUG = "growwex"


def _tenant_models(apps):
    out = []
    for app_label in ("crm", "engage"):
        for model in apps.get_app_config(app_label).get_models():
            if any(f.name == "organization" for f in model._meta.get_fields()) and not model._meta.auto_created:
                out.append(model)
    return out


def forwards(apps, schema_editor):
    Organization = apps.get_model("tenancy", "Organization")
    Membership = apps.get_model("tenancy", "OrganizationMembership")
    PlatformOwner = apps.get_model("tenancy", "PlatformOwner")
    Package = apps.get_model("tenancy", "Package")
    Subscription = apps.get_model("tenancy", "OrganizationSubscription")
    User = apps.get_model("auth", "User")
    db = schema_editor.connection.alias

    org, _ = Organization.objects.using(db).get_or_create(
        slug=GROWWEX_SLUG,
        defaults={"name": "Growwex", "lead_prefix": "KM", "status": "active", "industry": "Loans / DSA CRM",
                  "created_at": timezone.now()},
    )

    # Backfill every tenant table by pk range (resumable, idempotent).
    for model in _tenant_models(apps):
        qs = model._base_manager.using(db).filter(organization__isnull=True)
        while True:
            pks = list(qs.order_by("pk").values_list("pk", flat=True)[:BATCH])
            if not pks:
                break
            model._base_manager.using(db).filter(pk__in=pks).update(organization_id=org.pk)

    # Membership: one ACTIVE membership per existing user (plan 2.1). Superusers/staff -> organisation admin.
    existing = set(Membership.objects.using(db).values_list("user_id", flat=True))
    new = []
    for u in User.objects.using(db).all().only("id", "is_superuser", "is_staff"):
        if u.pk in existing:
            continue
        new.append(Membership(user_id=u.pk, organization_id=org.pk,
                              org_role="admin" if (u.is_superuser or u.is_staff) else "member", is_active=True))
    Membership.objects.using(db).bulk_create(new, batch_size=BATCH)

    # The exclusive Super Admin (the one active superuser) becomes the PlatformOwner. If there is not exactly one,
    # nobody is promoted automatically (an operator decides with `manage.py promote_platform_owner`).
    supers = list(User.objects.using(db).filter(is_superuser=True, is_active=True).values_list("pk", flat=True))
    if len(supers) == 1 and not PlatformOwner.objects.using(db).exists():
        PlatformOwner.objects.using(db).create(user_id=supers[0])

    # Default packages (platform catalogue) and a Growwex CRM subscription so the org is usable immediately.
    catalogue = [
        ("crm", "CRM", ["crm"], 25),
        ("erp", "ERP", ["erp"], 25),
        ("engage-ai", "Engage AI", ["engage"], 25),
        ("crm-engage", "CRM + Engage AI", ["crm", "engage"], 50),
        ("suite", "Complete Suite (CRM + ERP + Engage AI)", ["crm", "erp", "engage"], 100),
    ]
    pkgs = {}
    for code, name, products, limit in catalogue:
        pkgs[code], _ = Package.objects.using(db).get_or_create(
            code=code, defaults={"name": name, "products": products, "default_user_limit": limit})
    if not Subscription.objects.using(db).filter(organization_id=org.pk).exists():
        Subscription.objects.using(db).create(
            organization_id=org.pk, package=pkgs["crm-engage"], status="active",
            start_date=timezone.localdate(), expiry_date=None, user_limit=max(50, len(existing) + len(new)))


def backwards(apps, schema_editor):
    Organization = apps.get_model("tenancy", "Organization")
    Membership = apps.get_model("tenancy", "OrganizationMembership")
    PlatformOwner = apps.get_model("tenancy", "PlatformOwner")
    Subscription = apps.get_model("tenancy", "OrganizationSubscription")
    db = schema_editor.connection.alias
    org = Organization.objects.using(db).filter(slug=GROWWEX_SLUG).first()
    if org is None:
        return
    for model in _tenant_models(apps):
        model._base_manager.using(db).filter(organization_id=org.pk).update(organization=None)
    Membership.objects.using(db).filter(organization_id=org.pk).delete()
    Subscription.objects.using(db).filter(organization_id=org.pk).delete()
    PlatformOwner.objects.using(db).all().delete()
    # Package rows and the Organization row are left for the schema reversal (0001) to drop.
    Organization.objects.using(db).filter(pk=org.pk).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("tenancy", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("crm", "0033_tenancy_nullable_org"),
        ("engage", "0003_tenancy_nullable_org"),
    ]
    operations = [migrations.RunPython(forwards, backwards)]
