"""Small UI helpers shared by every template: ``{% load ui %}``."""
from django import template
from django.templatetags.static import static
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def icon(name, css_class=""):
    """
    Render one icon from the SVG sprite (static/img/icons.svg, Lucide, ISC licence).

        {% icon "users" %}              -> 18px icon
        {% icon "x" "icon-lg" %}        -> extra class

    The output is a single line on purpose: tests and templates match it with simple patterns.
    """
    cls = f"icon {css_class}".strip()
    return format_html(
        '<svg class="{}" aria-hidden="true" focusable="false"><use href="{}#i-{}"></use></svg>',
        cls, static("img/icons.svg"), name,
    )


@register.filter
def initials(user):
    """Two-letter initials for an avatar: 'Rohit Sharma' -> 'RS', 'rohit' -> 'RO'."""
    name = (user.get_full_name() or user.get_username() or "?").strip()
    parts = [p for p in name.replace(".", " ").replace("_", " ").split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[-1][0]).upper()
    return name[:2].upper()


@register.filter
def display_name(user):
    """Full name when set, otherwise the username (used for people lists)."""
    if not user:
        return ""
    return user.get_full_name() or user.get_username()


def _indian_group(n):
    s = str(int(n))
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


@register.filter
def inr(value):
    """12500000 -> ₹1,25,00,000 (Indian digit grouping). Empty / None -> an em dash."""
    if value in (None, ""):
        return "—"
    try:
        n = round(float(value))
    except (TypeError, ValueError):
        return "—"
    return ("-₹" if n < 0 else "₹") + _indian_group(abs(n))


@register.filter
def inr_short(value):
    """Compact rupees for cards: ₹45K, ₹12.5L, ₹1.2Cr."""
    try:
        n = float(value or 0)
    except (TypeError, ValueError):
        return "—"
    sign, n = ("-" if n < 0 else ""), abs(n)
    if n >= 1e7:
        out = f"{n / 1e7:.2f}".rstrip("0").rstrip(".") + "Cr"
    elif n >= 1e5:
        out = f"{n / 1e5:.1f}".rstrip("0").rstrip(".") + "L"
    elif n >= 1e3:
        out = f"{n / 1e3:.1f}".rstrip("0").rstrip(".") + "K"
    else:
        out = f"{n:.0f}"
    return f"{sign}₹{out}"


@register.filter
def intcomma_in(value):
    """Indian digit grouping without the rupee sign: 1248000 -> 12,48,000."""
    try:
        return _indian_group(round(float(value)))
    except (TypeError, ValueError):
        return value


@register.filter
def fu_actionable(obj):
    """True when this Lead/Contact's follow-up is pending and eligible (shared rule in crm/followups.py)."""
    from crm import followups
    return followups.is_actionable(obj)


@register.filter
def role_name(user):
    """The staff member's role as shown to admins (e.g. "Manager", "Super Admin")."""
    from crm import rbac
    return rbac.display_role(user)
