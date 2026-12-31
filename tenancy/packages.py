"""Package / subscription helpers: which products an organisation may use and how many users it may have."""
from django.utils import timezone

from .models import (OrganizationMembership, OrganizationSubscription, PRODUCT_CRM, SUB_ACTIVE, SUB_TRIAL)


def current_subscription(org_id):
    today = timezone.localdate()
    subs = (OrganizationSubscription.objects.select_related("package")
            .filter(organization_id=org_id, status__in=[SUB_ACTIVE, SUB_TRIAL], start_date__lte=today)
            .order_by("-start_date", "-id"))
    for s in subs:
        if not (s.expiry_date and s.expiry_date < today):
            return s
    return None


def products_for(org_id):
    """Set of product codes (crm / erp / engage) the organisation currently has. Empty when no live subscription."""
    sub = current_subscription(org_id)
    return set(sub.package.products) if sub else set()


def modules_for(org_id):
    sub = current_subscription(org_id)
    return (set(sub.package.module_permissions) | set(sub.extra_modules or [])) if sub else set()


def has_product(org_id, product):
    return product in products_for(org_id)


def user_limit(org_id):
    sub = current_subscription(org_id)
    return sub.user_limit if sub else 0


def active_user_count(org_id):
    return OrganizationMembership.objects.filter(organization_id=org_id, is_active=True).count()


def can_add_user(org_id):
    """True while the organisation is below its subscription's user limit."""
    return active_user_count(org_id) < user_limit(org_id)
