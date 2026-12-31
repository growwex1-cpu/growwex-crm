from django import template

from tenancy.invoice_pdf import inr as _inr

register = template.Library()


@register.filter
def inr(value):
    return _inr(value).replace("₹", "")
