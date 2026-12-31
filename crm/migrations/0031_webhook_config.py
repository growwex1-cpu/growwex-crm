# Settings > Integrations > n8n Automation: one row per n8n workflow webhook (schema step).
#
# ADDITIVE ONLY: creates one new table. No existing table, column or row is altered or deleted.
# The standard workflows are seeded by the next migration (0032), kept separate so the schema change and the data
# change never share one PostgreSQL transaction.
#
# Reverse: drops the new table.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("crm", "0030_requirements_credentials_permissions"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="WebhookConfig",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.CharField(max_length=60, unique=True)),
                ("name", models.CharField(max_length=120)),
                ("description", models.CharField(blank=True, max_length=300)),
                ("url", models.CharField(blank=True, max_length=500)),
                ("is_enabled", models.BooleanField(default=True)),
                ("is_system", models.BooleanField(default=False, help_text="Wired to built-in CRM code; can be disabled or cleared but not deleted.")),
                ("sort_order", models.PositiveIntegerField(default=100)),
                ("last_status", models.CharField(choices=[("unknown", "Not checked yet"), ("success", "Connected"), ("failed", "Failing")], default="unknown", max_length=10)),
                ("last_http_status", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("last_checked_at", models.DateTimeField(blank=True, null=True)),
                ("last_success_at", models.DateTimeField(blank=True, null=True)),
                ("last_error", models.CharField(blank=True, max_length=500)),
                ("last_error_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("updated_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["sort_order", "name"]},
        ),
    ]
