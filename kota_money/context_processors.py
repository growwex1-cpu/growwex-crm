from django.conf import settings

# Customer-facing brand. Change it here and every template follows. Internal identifiers (Django project
# name, DB, n8n/Android API contracts, export-file prefixes) intentionally stay as they were.
BRAND = {
    "name": "Growwex",
    "product": "Growwex CRM",
    "tagline": "Smart CRM. Bigger growth.",
    "assistant": "Growwex AI",
}


def site_settings(request):
    """
    Exposes select settings.py values to every template.
    This is how {{ N8N_FORM_URL }} becomes available globally,
    so the n8n URL only ever has to be defined in one place.
    """
    # The n8n webhook URL is a secret and is deliberately NOT exposed to templates (it used to be, and cost one query
    # per request). Admins see it masked on Settings > Integrations only.
    return {
        "BRAND": BRAND,
        "N8N_FORM_URL": settings.N8N_FORM_URL,
    }
