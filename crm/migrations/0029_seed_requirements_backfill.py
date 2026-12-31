# DATA migration. Two things, neither of which edits or deletes an existing business record:
#   1. Seeds the requirement catalogue from the Kota Broker flyer (crm/requirements_seed.py) - get_or_create, so it is
#      safe to run twice and never overwrites something an admin already created/edited.
#   2. Links EXISTING leads to the catalogue where their free-text `requirement` EXACTLY matches a catalogue name (or a
#      unique alias), case/space-insensitively. Unmatched or ambiguous leads keep their text and stay unlinked (they sync
#      to the default "Loans" tab, see docs). It uses queryset.update() on the two NEW columns only, so the requirement
#      text is never touched and NO post_save signal fires, so NO n8n sync event is queued for this backfill.
#
# It deliberately does NOT mark any e-mail address as verified. Ownership of existing staff addresses was never
# established, so every existing account starts UNVERIFIED and cannot receive password-reset links until the owner
# clicks a verification link or an authorised admin attests the address (Staff > Login & e-mail, or
# `manage.py verify_staff_emails`). The `email_verified` column is created by 0028 with default False.
#
# Reverse: removes nothing (the catalogue may already be edited by an admin and leads may reference it).

import unicodedata

from django.db import migrations


def _norm(text):
    return " ".join(unicodedata.normalize("NFKC", str(text or "")).lower().split())


def forwards(apps, schema_editor):
    from crm.requirements_seed import CATEGORIES, FIELDS, REQUIREMENTS

    Category = apps.get_model("crm", "RequirementCategory")
    Requirement = apps.get_model("crm", "Requirement")
    Field = apps.get_model("crm", "RequirementField")
    Lead = apps.get_model("crm", "Lead")

    cats, reqs = {}, {}
    for i, (key, name, name_hi, tab) in enumerate(CATEGORIES):
        cat, _ = Category.objects.get_or_create(
            key=key, defaults=dict(name=name, name_hi=name_hi, sheet_tab=tab, sort_order=(i + 1) * 10, is_active=True))
        cats[key] = cat
    for key, rows in REQUIREMENTS.items():
        for j, (name, name_hi, aliases, amt_req, hint, call_req) in enumerate(rows):
            req, _ = Requirement.objects.get_or_create(
                category=cats[key], name=name,
                defaults=dict(name_hi=name_hi, aliases=aliases, amount_required=amt_req, amount_hint=hint,
                              calling_required=call_req, sort_order=(j + 1) * 10, is_active=True))
            reqs[(key, name)] = req
    for key, rows in FIELDS.items():
        for k, (req_name, fkey, label, ftype, required, options, help_text) in enumerate(rows):
            Field.objects.get_or_create(
                category=cats[key], requirement=reqs[(key, req_name)] if req_name else None, key=fkey,
                defaults=dict(label=label, field_type=ftype, required=required, options="\n".join(options),
                              help_text=help_text, sort_order=(k + 1) * 10, is_active=True))

    # ---- link existing leads (exact name / unique alias only; never guesses)
    by_text, alias_owner = {}, {}
    for req in Requirement.objects.select_related("category"):
        by_text.setdefault(_norm(req.name), req)
        if req.name_hi:
            by_text.setdefault(_norm(req.name_hi), req)
        for alias in [a for a in req.aliases.split(",") if a.strip()]:
            alias_owner.setdefault(_norm(alias), set()).add(req.pk)
    unique_alias = {a: next(iter(ids)) for a, ids in alias_owner.items() if len(ids) == 1}
    by_id = {r.pk: r for r in Requirement.objects.select_related("category")}

    texts = (Lead.objects.filter(requirement_ref__isnull=True).exclude(requirement="")
             .values_list("requirement", flat=True).distinct())
    for text in list(texts):
        key = _norm(text)
        req = by_text.get(key) or by_id.get(unique_alias.get(key))
        if req is not None:
            Lead.objects.filter(requirement=text, requirement_ref__isnull=True).update(
                requirement_ref=req, requirement_category=req.category)


class Migration(migrations.Migration):

    dependencies = [
        ('crm', '0028_requirements_and_auth_tokens'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
