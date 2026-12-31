# Engage AI Phase 03 (fan-out): durable raw-event inbox and forwarding outbox. Purely additive: two NEW tables.
# Reverse: drops them (events already delivered are unaffected; undelivered forwards would be lost, so drain first).

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('engage', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='WhatsAppRawEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('body', models.BinaryField()),
                ('body_sha256', models.CharField(max_length=64, unique=True)),
                ('signature_256', models.CharField(blank=True, max_length=100)),
                ('signature_sha1', models.CharField(blank=True, max_length=100)),
                ('content_type', models.CharField(blank=True, max_length=100)),
                ('user_agent', models.CharField(blank=True, max_length=200)),
                ('received_at', models.DateTimeField(auto_now_add=True, db_index=True)),
                ('arrived_forwarded', models.BooleanField(default=False)),
                ('local_status', models.CharField(default='pending', max_length=10)),
                ('local_attempts', models.PositiveSmallIntegerField(default=0)),
                ('local_error', models.CharField(blank=True, max_length=300)),
                ('local_done_at', models.DateTimeField(blank=True, null=True)),
            ],
        ),
        migrations.CreateModel(
            name='WhatsAppForwardDelivery',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('target', models.CharField(max_length=20)),
                ('status', models.CharField(default='pending', max_length=12)),
                ('attempts', models.PositiveSmallIntegerField(default=0)),
                ('next_attempt_at', models.DateTimeField()),
                ('last_attempt_at', models.DateTimeField(blank=True, null=True)),
                ('delivered_at', models.DateTimeField(blank=True, null=True)),
                ('last_http_status', models.PositiveSmallIntegerField(blank=True, null=True)),
                ('last_error', models.CharField(blank=True, max_length=300)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('event', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='deliveries', to='engage.whatsapprawevent')),
            ],
        ),
        migrations.AddIndex(
            model_name='whatsappforwarddelivery',
            index=models.Index(fields=['status', 'next_attempt_at'], name='engage_wfd_due_idx'),
        ),
        migrations.AddConstraint(
            model_name='whatsappforwarddelivery',
            constraint=models.UniqueConstraint(fields=('event', 'target'), name='engage_wfd_event_target_uniq'),
        ),
    ]
