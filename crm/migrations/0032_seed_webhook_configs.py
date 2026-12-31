# Seeds the ten standard n8n workflow rows (data step; the table is created by 0031).
#
# * Lead Sync is seeded from the CURRENT admin-saved values (Setting "n8n_webhook_url" / "n8n_enabled"), so whatever an
#   admin configured before keeps working unchanged. Those Setting rows are NOT modified or removed (the new screen also
#   keeps them in step), so rolling the code back to the previous release still finds its configuration.
# * Environment variables are never copied into the database (a secret would be frozen there and go stale): a blank URL
#   on a system workflow means "use the environment variable", exactly as before.
# * Idempotent: a row is created only when its key does not exist, so re-running never overwrites an admin's edit.
#
# Reverse: deletes only the seeded rows (the legacy Setting rows were never touched).

from django.db import migrations

# (key, name, description, is_system, sort_order)
SEED = [
    ("lead_sync", "Lead Sync", "Sends new and updated leads to n8n (Google Sheets, Gmail, WhatsApp).", True, 10),
    ("password_reset_email", "Password Reset Email", "Delivers password-reset and password-changed e-mails. Django creates and validates the secure token; n8n only sends the e-mail.", True, 20),
    ("staff_welcome_email", "Staff Welcome Email", "Delivers the staff e-mail-verification / onboarding e-mail.", True, 30),
    ("followup_reminders", "Follow-up Reminders", "Workflow that reminds staff about due follow-ups.", True, 40),
    ("whatsapp_automation", "WhatsApp Automation", "Workflow that sends WhatsApp messages to leads and customers.", True, 50),
    ("contact_sync", "Contact Sync", "Workflow that mirrors contacts to an external sheet or service.", True, 60),
    ("bulk_whatsapp_campaigns", "Bulk WhatsApp Campaigns", "Workflow that sends WhatsApp campaigns to a segment.", True, 70),
    ("custom_workflow_1", "Custom Workflow 1", "Spare slot for your own n8n workflow.", False, 110),
    ("custom_workflow_2", "Custom Workflow 2", "Spare slot for your own n8n workflow.", False, 120),
    ("custom_workflow_3", "Custom Workflow 3", "Spare slot for your own n8n workflow.", False, 130),
]


def seed(apps, schema_editor):
    WebhookConfig = apps.get_model("crm", "WebhookConfig")
    Setting = apps.get_model("crm", "Setting")
    legacy = dict(Setting.objects.filter(key__in=["n8n_webhook_url", "n8n_enabled"]).values_list("key", "value"))
    for key, name, description, is_system, order in SEED:
        defaults = {"name": name, "description": description, "is_system": is_system, "sort_order": order,
                    "url": "", "is_enabled": True}
        if key == "lead_sync":
            defaults["url"] = (legacy.get("n8n_webhook_url") or "").strip()[:500]
            if "n8n_enabled" in legacy:
                defaults["is_enabled"] = str(legacy["n8n_enabled"]).strip().lower() in ("1", "true", "yes", "on")
        WebhookConfig.objects.get_or_create(key=key, defaults=defaults)


def unseed(apps, schema_editor):
    # The table is dropped by the schema reversal that follows; nothing else to restore.
    apps.get_model("crm", "WebhookConfig").objects.filter(key__in=[row[0] for row in SEED]).delete()




class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0031_webhook_config"),
    ]

    operations = [
        migrations.RunPython(seed, unseed),
    ]
