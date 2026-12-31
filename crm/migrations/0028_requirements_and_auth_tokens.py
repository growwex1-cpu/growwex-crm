# Dynamic requirements catalogue + secure e-mail tokens + automation ledger.
#
# PURELY ADDITIVE: new tables, new nullable / defaulted columns. No column is renamed, dropped or rewritten, so every
# existing lead, contact, staff account, migration and n8n payload key keeps working. (loan_amount / bank_calling are
# relabelled "Amount" / "Calling On The Behalf Of" at the Python level only - the AlterField operations below change
# verbose_name, which is a state-only change with no SQL.)
#
# Reverse: all operations are reversible (the new tables/columns are simply dropped); no historical data is touched.

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('crm', '0027_engage_permissions'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='RequirementCategory',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.SlugField(help_text='Internal key. Cannot be changed after creation.', max_length=40, unique=True)),
                ('name', models.CharField(max_length=100)),
                ('name_hi', models.CharField(blank=True, max_length=100, verbose_name='Name (Hindi)')),
                ('sheet_tab', models.CharField(help_text='Leads of this category are written to this tab. Letters, digits, spaces and & - _ ( ) only; the characters : \\ / ? * [ ] are not allowed by Google Sheets.', max_length=100, verbose_name='Google Sheet tab')),
                ('description', models.CharField(blank=True, max_length=200)),
                ('sort_order', models.PositiveIntegerField(db_index=True, default=0)),
                ('is_active', models.BooleanField(default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name_plural': 'requirement categories',
                'ordering': ['sort_order', 'id'],
            },
        ),
        migrations.CreateModel(
            name='Requirement',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=150)),
                ('name_hi', models.CharField(blank=True, max_length=150, verbose_name='Name (Hindi)')),
                ('aliases', models.CharField(blank=True, help_text="Extra search words, comma separated (e.g. 'mudra, startup, msme').", max_length=300)),
                ('amount_required', models.BooleanField(default=True, help_text='Is the Amount mandatory for this requirement? (Turn off for e.g. registry / mutation work.)')),
                ('amount_hint', models.CharField(blank=True, help_text="Short hint under the Amount box, e.g. 'Loan amount needed' or 'Sum assured'.", max_length=80)),
                ('calling_required', models.BooleanField(default=True, help_text="Is 'Calling On The Behalf Of' mandatory?")),
                ('sort_order', models.PositiveIntegerField(db_index=True, default=0)),
                ('is_active', models.BooleanField(default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('category', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='requirements', to='crm.requirementcategory')),
            ],
            options={
                'ordering': ['category__sort_order', 'sort_order', 'id'],
            },
        ),
        migrations.AddConstraint(
            model_name='requirement',
            constraint=models.UniqueConstraint(fields=('category', 'name'), name='uniq_requirement_name_per_category'),
        ),
        migrations.CreateModel(
            name='RequirementField',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.SlugField(help_text='Internal key used to store the answer. Cannot be changed after creation.', max_length=60)),
                ('label', models.CharField(max_length=100)),
                ('field_type', models.CharField(choices=[('text', 'Short text'), ('textarea', 'Long text'), ('number', 'Number'), ('amount', 'Amount (Rs)'), ('select', 'Dropdown'), ('yesno', 'Yes / No'), ('date', 'Date')], default='text', max_length=10)),
                ('required', models.BooleanField(default=False)),
                ('options', models.TextField(blank=True, help_text='Dropdown choices, ONE PER LINE.')),
                ('help_text', models.CharField(blank=True, max_length=200)),
                ('placeholder', models.CharField(blank=True, max_length=100)),
                ('sheet_column', models.CharField(blank=True, help_text='Optional: also write the answer to its own column with this exact header (must exist on the tab). Answers always appear in the Details column as well.', max_length=60)),
                ('sort_order', models.PositiveIntegerField(db_index=True, default=0)),
                ('is_active', models.BooleanField(default=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('category', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='fields', to='crm.requirementcategory')),
                ('requirement', models.ForeignKey(blank=True, help_text='Leave empty to show this question for every requirement in the category.', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='fields', to='crm.requirement')),
            ],
            options={
                'ordering': ['sort_order', 'id'],
            },
        ),
        migrations.AddConstraint(
            model_name='requirementfield',
            constraint=models.UniqueConstraint(fields=('category', 'requirement', 'key'), name='uniq_reqfield_key_per_scope'),
        ),

        # ---- Lead: new nullable / defaulted columns + relabelled business names (no SQL for the AlterFields)
        migrations.AddField(
            model_name='lead',
            name='requirement_category',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='leads', to='crm.requirementcategory'),
        ),
        migrations.AddField(
            model_name='lead',
            name='requirement_ref',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='leads', to='crm.requirement'),
        ),
        migrations.AddField(
            model_name='lead',
            name='extra_data',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name='lead',
            name='sheet_tab',
            field=models.CharField(blank=True, default='', max_length=100),
        ),
        migrations.AddField(
            model_name='lead',
            name='create_token',
            field=models.CharField(blank=True, max_length=64, null=True, unique=True),
        ),
        migrations.AlterField(
            model_name='lead',
            name='loan_amount',
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True, verbose_name='Amount'),
        ),
        migrations.AlterField(
            model_name='lead',
            name='bank_calling',
            field=models.CharField(blank=True, max_length=200, verbose_name='Calling On The Behalf Of'),
        ),
        migrations.AddIndex(
            model_name='lead',
            index=models.Index(fields=['requirement_category', 'status'], name='lead_category_status_idx'),
        ),

        # ---- Staff: verified e-mail
        migrations.AddField(
            model_name='staffprofile',
            name='email_verified',
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name='staffprofile',
            name='email_verified_at',
            field=models.DateTimeField(blank=True, null=True),
        ),

        # ---- Secure tokens, rate-limit log, automation ledger
        migrations.CreateModel(
            name='AuthToken',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('purpose', models.CharField(choices=[('password_reset', 'Password reset'), ('verify_email', 'E-mail verification')], max_length=20)),
                ('email', models.EmailField(help_text="The address the link was sent to. A verification link only works while it is still the account's address.", max_length=254)),
                ('token_hash', models.CharField(max_length=64, unique=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('expires_at', models.DateTimeField()),
                ('used_at', models.DateTimeField(blank=True, null=True)),
                ('requested_ip', models.GenericIPAddressField(blank=True, null=True)),
                ('delivery_status', models.CharField(choices=[('pending', 'Pending'), ('sent', 'Sent'), ('failed', 'Failed')], default='pending', max_length=10)),
                ('delivery_attempts', models.PositiveSmallIntegerField(default=0)),
                ('last_error', models.TextField(blank=True)),
                ('delivered_at', models.DateTimeField(blank=True, null=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='auth_tokens', to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddIndex(
            model_name='authtoken',
            index=models.Index(fields=['user', 'purpose', 'used_at'], name='authtoken_user_purpose_idx'),
        ),
        migrations.AddIndex(
            model_name='authtoken',
            index=models.Index(fields=['delivery_status', 'created_at'], name='authtoken_delivery_idx'),
        ),
        migrations.CreateModel(
            name='AuthRequestLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('kind', models.CharField(default='password_reset', max_length=20)),
                ('subject_hash', models.CharField(db_index=True, max_length=64)),
                ('ip', models.GenericIPAddressField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
            ],
        ),
        migrations.AddIndex(
            model_name='authrequestlog',
            index=models.Index(fields=['kind', 'ip', 'created_at'], name='authreq_ip_idx'),
        ),
        migrations.CreateModel(
            name='AutomationLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('key', models.CharField(max_length=200, unique=True)),
                ('kind', models.CharField(db_index=True, max_length=40)),
                ('detail', models.JSONField(blank=True, default=dict)),
                ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
            ],
        ),
    ]
