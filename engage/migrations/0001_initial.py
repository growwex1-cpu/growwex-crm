# Engage AI Phase 03: WhatsApp Cloud API foundation. Purely additive: creates four NEW tables; no existing table,
# row or migration is touched. Depends on the CRM's latest migration only because WhatsAppMessage links to crm.Contact.
# Reverse: drops the four new tables (the CRM is unaffected).

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('crm', '0027_engage_permissions'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='WhatsAppApiError',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('operation', models.CharField(max_length=30)),
                ('http_status', models.PositiveSmallIntegerField(blank=True, null=True)),
                ('code', models.CharField(blank=True, max_length=20)),
                ('message', models.CharField(max_length=400)),
                ('fbtrace_id', models.CharField(blank=True, max_length=60)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
            options={
                'ordering': ['-created_at', '-id'],
            },
        ),
        migrations.CreateModel(
            name='WhatsAppConfig',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('workspace_key', models.CharField(default='default', max_length=40, unique=True)),
                ('waba_id', models.CharField(blank=True, max_length=30)),
                ('phone_number_id', models.CharField(blank=True, max_length=30)),
                ('app_id', models.CharField(blank=True, max_length=30)),
                ('graph_version', models.CharField(default='v23.0', max_length=10)),
                ('access_token_enc', models.TextField(blank=True)),
                ('access_token_last4', models.CharField(blank=True, max_length=4)),
                ('app_secret_enc', models.TextField(blank=True)),
                ('app_secret_last4', models.CharField(blank=True, max_length=4)),
                ('verify_token_enc', models.TextField(blank=True)),
                ('verify_token_last4', models.CharField(blank=True, max_length=4)),
                ('test_recipients', models.TextField(blank=True)),
                ('connection_status', models.CharField(default='unknown', max_length=12)),
                ('display_phone_number', models.CharField(blank=True, max_length=40)),
                ('verified_name', models.CharField(blank=True, max_length=120)),
                ('quality_rating', models.CharField(blank=True, max_length=20)),
                ('waba_name', models.CharField(blank=True, max_length=120)),
                ('last_checked_at', models.DateTimeField(blank=True, null=True)),
                ('last_success_at', models.DateTimeField(blank=True, null=True)),
                ('last_error', models.CharField(blank=True, max_length=500)),
                ('webhook_verified_at', models.DateTimeField(blank=True, null=True)),
                ('last_webhook_at', models.DateTimeField(blank=True, null=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('updated_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='WhatsAppWebhookEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('dedupe_key', models.CharField(max_length=200, unique=True)),
                ('kind', models.CharField(max_length=10)),
                ('wamid', models.CharField(db_index=True, max_length=128)),
                ('status_value', models.CharField(blank=True, max_length=12)),
                ('event_at', models.DateTimeField(blank=True, null=True)),
                ('error_code', models.CharField(blank=True, max_length=20)),
                ('error_message', models.CharField(blank=True, max_length=300)),
                ('applied', models.BooleanField(default=False)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name='WhatsAppMessage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('direction', models.CharField(max_length=3)),
                ('wamid', models.CharField(blank=True, max_length=128, null=True, unique=True)),
                ('wa_id', models.CharField(db_index=True, max_length=20)),
                ('message_type', models.CharField(default='text', max_length=30)),
                ('body', models.TextField(blank=True)),
                ('template_name', models.CharField(blank=True, max_length=512)),
                ('template_language', models.CharField(blank=True, max_length=12)),
                ('status', models.CharField(db_index=True, max_length=12)),
                ('is_test', models.BooleanField(default=False)),
                ('error_code', models.CharField(blank=True, max_length=20)),
                ('error_message', models.CharField(blank=True, max_length=300)),
                ('provider_at', models.DateTimeField(blank=True, null=True)),
                ('sent_at', models.DateTimeField(blank=True, null=True)),
                ('delivered_at', models.DateTimeField(blank=True, null=True)),
                ('read_at', models.DateTimeField(blank=True, null=True)),
                ('failed_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('contact', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='crm.contact')),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'ordering': ['-created_at', '-id'],
            },
        ),
        migrations.AddIndex(
            model_name='whatsappmessage',
            index=models.Index(fields=['direction', 'created_at'], name='engage_wam_dir_created_idx'),
        ),
        migrations.AddIndex(
            model_name='whatsappmessage',
            index=models.Index(fields=['wa_id', 'direction', 'provider_at'], name='engage_wam_window_idx'),
        ),
    ]
