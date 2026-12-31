"""
Requirement catalogue - database glue (the pure rules live in crm/catalog.py).

What this module does
  * catalog_payload()          the JSON the Create/Edit Lead page embeds (searchable list + conditional fields)
  * fields_for(requirement)    the ACTIVE conditional fields for one requirement (category-wide + requirement-specific)
  * resolve_requirement(...)   turns the submitted id (or, for old API clients, a legacy name) into a Requirement
  * clean_dynamic_values(...)  server-side validation of every conditional answer (the browser is never trusted)
  * sync_fields(lead)          the additive keys the n8n / Google-Sheets payload carries (tab, details, sheet_row ...)
"""
from django.conf import settings
from django.db.models import Q

from . import catalog
from .models import Requirement, RequirementCategory, RequirementField

FIELD_PREFIX = "df_"


def input_name(key):
    return FIELD_PREFIX + key


def default_sheet_tab():
    return catalog.safe_sheet_tab(getattr(settings, "CRM_DEFAULT_SHEET_TAB", "Loans"))


# ------------------------------------------------------------------ reading the catalogue
def _field_dict(f):
    return {
        "key": f.key, "label": f.label, "type": f.field_type, "required": f.required,
        "options": catalog.parse_options(f.options) if f.field_type == "select" else [],
        "help": f.help_text, "placeholder": f.placeholder, "sheet_column": f.sheet_column,
    }


def fields_for(requirement):
    """ACTIVE fields for one requirement. A requirement-specific field overrides a category-wide one with the same key."""
    if requirement is None:
        return []
    rows = RequirementField.objects.filter(category_id=requirement.category_id, is_active=True).filter(
        Q(requirement__isnull=True) | Q(requirement_id=requirement.pk))
    merged = {}
    for f in rows.order_by("sort_order", "id"):
        if f.requirement_id is None and f.key in merged:
            continue
        merged[f.key] = f
    ordered = sorted(merged.values(), key=lambda f: (f.sort_order, f.id))
    return [_field_dict(f) for f in ordered]


def catalog_payload(include=None):
    """
    Everything the browser needs, in 3 queries. `include` = a Requirement that must be present even if an admin has
    since disabled it (editing an old lead must still show its current requirement).
    """
    cats = {c.pk: c for c in RequirementCategory.objects.filter(is_active=True)}
    reqs = list(Requirement.objects.filter(is_active=True, category__is_active=True).select_related("category"))
    if include is not None and include.pk not in {r.pk for r in reqs}:
        reqs.append(include)
        cats.setdefault(include.category_id, include.category)
    fields = list(RequirementField.objects.filter(is_active=True, category_id__in=cats.keys())
                  .order_by("sort_order", "id"))
    by_category, by_requirement = {}, {}
    for f in fields:
        (by_category if f.requirement_id is None else by_requirement).setdefault(
            f.category_id if f.requirement_id is None else f.requirement_id, []).append(f)

    out_reqs = []
    for r in sorted(reqs, key=lambda r: (r.category.sort_order, r.category_id, r.sort_order, r.pk)):
        merged = {}
        for f in by_category.get(r.category_id, []):
            merged[f.key] = f
        for f in by_requirement.get(r.pk, []):
            merged[f.key] = f
        ordered = sorted(merged.values(), key=lambda f: (f.sort_order, f.id))
        out_reqs.append({
            "id": r.pk, "name": r.name, "name_hi": r.name_hi, "aliases": r.alias_list,
            "category_id": r.category_id, "category": r.category.name,
            "amount_required": r.amount_required, "amount_hint": r.amount_hint,
            "calling_required": r.calling_required,
            "fields": [_field_dict(f) for f in ordered],
        })
    return {
        "categories": [{"id": c.pk, "key": c.key, "name": c.name, "name_hi": c.name_hi, "tab": c.sheet_tab}
                       for c in sorted(cats.values(), key=lambda c: (c.sort_order, c.pk))],
        "requirements": out_reqs,
    }


def selectable_requirements():
    return list(Requirement.objects.filter(is_active=True, category__is_active=True).select_related("category"))


def _as_dict(r):
    return {"name": r.name, "name_hi": r.name_hi, "aliases": r.alias_list, "category": r.category.name, "obj": r}


def resolve_requirement(ref_id=None, legacy_text="", current=None):
    """
    Returns (Requirement | None, message).
      * ref_id given     -> that requirement, if it is active (or it is the lead's own current one).
      * no ref_id        -> exact-name match of the legacy text (old API / scripts / existing tests). Never fuzzy.
    """
    if ref_id not in (None, ""):
        try:
            pk = int(ref_id)
        except (TypeError, ValueError):
            return None, "Choose a requirement from the list."
        req = Requirement.objects.select_related("category").filter(pk=pk).first()
        if req is None:
            return None, "That requirement no longer exists. Choose another."
        if (not req.is_active or not req.category.is_active) and not (current and current.pk == req.pk):
            return None, "That requirement has been switched off. Choose another."
        return req, ""
    text = " ".join(str(legacy_text or "").split())
    if text:
        match = catalog.resolve_by_name(text, [_as_dict(r) for r in selectable_requirements()])
        if match:
            return match["obj"], ""
    return None, ""


# ------------------------------------------------------------------ validating answers
def clean_dynamic_values(requirement, data, existing=None, keep_existing=False):
    """
    data: any mapping with .get (request.POST). Returns (extra_data, errors).
    extra_data = {key: {"label","value","type"}} for every non-blank answer.
    errors     = {input_name: message} so the form can show each message under its own box.
    keep_existing: carry over old answers whose field is no longer asked (same requirement, field disabled by admin).
    """
    extra, errors = {}, {}
    active = fields_for(requirement)
    active_keys = {f["key"] for f in active}
    for f in active:
        value, error = catalog.validate_field_value(
            {"label": f["label"], "field_type": f["type"], "required": f["required"], "options": f["options"]},
            data.get(input_name(f["key"])))
        if error:
            errors[input_name(f["key"])] = error
        elif value != "":
            extra[f["key"]] = {"label": f["label"], "value": value, "type": f["type"]}
    if keep_existing and existing:
        for key, item in existing.items():
            if key not in active_keys and isinstance(item, dict):
                extra.setdefault(key, item)
    return extra, errors


def initial_values(extra_data):
    """{input_name: stored value} to pre-fill the dynamic inputs when editing."""
    out = {}
    for k, v in (extra_data or {}).items():
        if isinstance(v, dict):
            val = v.get("value", "")
            out[input_name(k)] = catalog.display_value("date", val) if v.get("type") == "date" else val
    return out


def detail_items(extra_data):
    """[(label, display)] in a stable order, for the lead page and the Sheet 'Details' column."""
    items = []
    for key, item in (extra_data or {}).items():
        if isinstance(item, dict) and str(item.get("value", "")).strip():
            items.append((item.get("label") or key.replace("_", " ").title(),
                          catalog.display_value(item.get("type"), item.get("value"))))
    return items


# ------------------------------------------------------------------ Google Sheet / n8n payload
def sheet_tab_for(lead):
    cat = lead.requirement_category if lead.requirement_category_id else None
    return catalog.safe_sheet_tab(cat.sheet_tab, fallback=default_sheet_tab()) if cat else default_sheet_tab()


def _previous_tab(lead, new_tab):
    """The tab that currently holds this lead's row, if it differs from where it must go now (so n8n can move it)."""
    old = lead.sheet_tab or (default_sheet_tab() if lead.n8n_last_sync else "")
    return old if old and old != new_tab else ""


def _extra_columns(lead):
    cols = {}
    if not lead.extra_data or not lead.requirement_category_id:
        return cols
    wanted = {f.key: f.sheet_column for f in
              RequirementField.objects.filter(category_id=lead.requirement_category_id).exclude(sheet_column="")}
    for key, item in lead.extra_data.items():
        header = wanted.get(key)
        if header and isinstance(item, dict):
            cols[header] = catalog.display_value(item.get("type"), item.get("value"))
    return cols


def sync_fields(lead, base):
    """
    ADDITIVE keys for build_sync_payload(). `base` is the legacy payload dict (already containing name, status ...);
    it is only read. Nothing legacy is changed or removed.
    """
    tab = sheet_tab_for(lead)
    details = detail_items(lead.extra_data)
    core = {
        "Lead ID": base.get("lead_reference_id", ""), "Date (DD/MM/YYYY)": base.get("date", ""),
        "Full Name": base.get("name", ""), "Contact No.": base.get("contact_no", ""),
        "Work Profile": base.get("work_profile", ""), "Income": base.get("income", ""),
        "Requirement": base.get("requirement", ""), "Amount": base.get("loan_amount", ""),
        "Calling On The Behalf Of": base.get("bank_calling", ""), "Status": base.get("status", ""),
        "Reference by": base.get("reference_by", ""), "Assigned To": base.get("assigned_to", ""),
        "Category": lead.requirement_category.name if lead.requirement_category_id else "",
    }
    row = catalog.build_sheet_row(core, details, _extra_columns(lead))
    return {
        "amount": base.get("loan_amount", ""),
        "calling_on_behalf_of": base.get("bank_calling", ""),
        "requirement_category": core["Category"],
        "requirement_category_key": lead.requirement_category.key if lead.requirement_category_id else "",
        "sheet_tab": tab,
        "previous_sheet_tab": _previous_tab(lead, tab),
        "details": row["Details"],
        "extra_fields": {label: val for label, val in details},
        "sheet_row": row,
    }
