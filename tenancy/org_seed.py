"""Starting data every organisation needs: without a requirement list no lead can be created at all.

Uses the standard catalogue shipped with the code (never another organisation's customised lists). Idempotent: an
organisation that already has requirements or document types is left exactly as it is."""
from .context import organization_context

DEFAULT_DOCUMENTS = ["Aadhaar Card", "PAN Card", "Photograph", "Salary Slip", "Bank Statement", "ITR", "Address Proof"]


def seed_organisation(org):
    """Returns (requirements added, document types added)."""
    from crm.models import DocumentType, Requirement, RequirementCategory, RequirementField
    from crm.requirements_seed import CATEGORIES, FIELDS, REQUIREMENTS

    added_requirements = added_documents = 0
    with organization_context(org):
        if not RequirementCategory.objects.exists():
            cats, reqs = {}, {}
            for i, (key, name, name_hi, tab) in enumerate(CATEGORIES):
                cats[key] = RequirementCategory.objects.create(key=key, name=name, name_hi=name_hi, sheet_tab=tab, sort_order=(i + 1) * 10)
            for key, rows in REQUIREMENTS.items():
                for j, (name, name_hi, aliases, amount, hint, calling) in enumerate(rows):
                    reqs[(key, name)] = Requirement.objects.create(category=cats[key], name=name, name_hi=name_hi, aliases=aliases,
                                                                   amount_required=amount, amount_hint=hint, calling_required=calling,
                                                                   sort_order=(j + 1) * 10)
                    added_requirements += 1
            for key, rows in FIELDS.items():
                for k, (req_name, fkey, label, ftype, required, options, help_text) in enumerate(rows):
                    RequirementField.objects.create(category=cats[key], requirement=reqs[(key, req_name)] if req_name else None, key=fkey,
                                                    label=label, field_type=ftype, required=required, options="\n".join(options),
                                                    help_text=help_text, sort_order=(k + 1) * 10)
        if not DocumentType.objects.exists():
            for i, name in enumerate(DEFAULT_DOCUMENTS, start=1):
                DocumentType.objects.create(name=name, sort_order=i * 10)
                added_documents += 1
    return added_requirements, added_documents
