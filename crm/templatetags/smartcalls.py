"""``{% load smartcalls %}`` then ``{% call_buttons "lead" lead %}`` / ``{% call_buttons "contact" contact %}`` / compact variant."""
from django import template
from django.urls import reverse

from crm.smartcalls import links

register = template.Library()


@register.inclusion_tag("partials/call_buttons.html")
def call_buttons(kind, obj, compact=False):
    phone = obj.contact_number if kind == "lead" else obj.phone
    return {
        "kind": kind, "pk": obj.pk, "compact": compact,
        "tel": links.tel_href(phone), "wa": links.whatsapp_href(phone),
        "attempt_url": reverse("smartcall_attempt", args=[kind, obj.pk]),
    }


@register.filter
def duration_label(seconds):
    m, s = divmod(int(seconds or 0), 60)
    return f"{m}m {s:02d}s" if m else f"{s}s"
