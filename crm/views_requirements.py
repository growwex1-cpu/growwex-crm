"""
Settings > Requirements: admin-configurable categories, requirements and conditional form fields.
Permission: requirements_manage. Nothing is hard-deleted except a conditional field DEFINITION (answers already saved
on leads keep their own label snapshot); categories and requirements are DISABLED instead, so history never breaks.
Every change is audit-logged.
"""
from django import forms
from django.contrib import messages
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from . import filters, catalog, services
from .decorators import permission_required
from .forms import TEXT_WIDGET
from .models import Lead, Requirement, RequirementCategory, RequirementField

CHECK = forms.CheckboxInput()


def _clean_tab(value):
    tab = " ".join(str(value or "").split())
    if not tab or catalog.safe_sheet_tab(tab) != tab:
        raise forms.ValidationError("Tab names cannot contain : \\ / ? * [ ] and must be 1-100 characters.")
    return tab


class CategoryForm(forms.ModelForm):
    class Meta:
        model = RequirementCategory
        fields = ["key", "name", "name_hi", "sheet_tab", "description", "sort_order", "is_active"]
        widgets = {f: forms.TextInput(attrs=TEXT_WIDGET) for f in ("key", "name", "name_hi", "sheet_tab", "description")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["key"].disabled = True       # the key is what code/sheets refer to: immutable
        self.fields["sort_order"].widget = forms.NumberInput(attrs=TEXT_WIDGET)

    def clean_key(self):
        key = self.cleaned_data["key"] if not self.instance.pk else self.instance.key
        if not self.instance.pk and RequirementCategory.objects.filter(key=key).exists():
            raise forms.ValidationError("A category with this key already exists.")
        return key

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        qs = RequirementCategory.objects.filter(name__iexact=name).exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("A category with this name already exists.")
        return name

    def clean_sheet_tab(self):
        return _clean_tab(self.cleaned_data["sheet_tab"])


class RequirementForm(forms.ModelForm):
    class Meta:
        model = Requirement
        fields = ["category", "name", "name_hi", "aliases", "amount_required", "amount_hint", "calling_required",
                  "sort_order", "is_active"]
        widgets = {f: forms.TextInput(attrs=TEXT_WIDGET) for f in ("name", "name_hi", "aliases", "amount_hint")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = RequirementCategory.objects.all()
        self.fields["category"].widget.attrs.update(TEXT_WIDGET)
        self.fields["sort_order"].widget = forms.NumberInput(attrs=TEXT_WIDGET)

    def clean(self):
        cleaned = super().clean()
        name, cat = " ".join((cleaned.get("name") or "").split()), cleaned.get("category")
        if name and cat:
            dup = Requirement.objects.filter(category=cat, name__iexact=name).exclude(pk=self.instance.pk)
            if dup.exists():
                self.add_error("name", "This category already has a requirement with that name.")
            cleaned["name"] = name
        return cleaned


class FieldForm(forms.ModelForm):
    class Meta:
        model = RequirementField
        fields = ["category", "requirement", "label", "key", "field_type", "required", "options", "help_text",
                  "placeholder", "sheet_column", "sort_order", "is_active"]
        widgets = {
            "label": forms.TextInput(attrs=TEXT_WIDGET), "key": forms.TextInput(attrs=TEXT_WIDGET),
            "help_text": forms.TextInput(attrs=TEXT_WIDGET), "placeholder": forms.TextInput(attrs=TEXT_WIDGET),
            "sheet_column": forms.TextInput(attrs=TEXT_WIDGET), "options": forms.Textarea(attrs={**TEXT_WIDGET, "rows": 4}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["category"].queryset = RequirementCategory.objects.all()
        self.fields["requirement"].queryset = Requirement.objects.select_related("category")
        self.fields["requirement"].required = False
        self.fields["requirement"].empty_label = "Every requirement in the category"
        for name in ("category", "requirement", "field_type"):
            self.fields[name].widget.attrs.update(TEXT_WIDGET)
        self.fields["sort_order"].widget = forms.NumberInput(attrs=TEXT_WIDGET)
        self.fields["key"].required = False
        self.fields["key"].help_text = "Leave blank to build it from the label. Cannot be changed after creation."
        if self.instance.pk:
            self.fields["key"].disabled = True
            self.fields["category"].disabled = True

    def clean(self):
        cleaned = super().clean()
        cat, req = cleaned.get("category") or getattr(self.instance, "category", None), cleaned.get("requirement")
        if req is not None and cat is not None and req.category_id != cat.pk:
            self.add_error("requirement", "That requirement belongs to a different category.")
        key = self.instance.key if self.instance.pk else (cleaned.get("key") or catalog.slugify_key(cleaned.get("label")))
        if not key:
            self.add_error("label", "Give the field a name using letters or digits.")
        elif cat is not None and not self.errors:
            dup = RequirementField.objects.filter(category=cat, key=key, requirement=req).exclude(pk=self.instance.pk)
            if dup.exists():
                self.add_error("label", "A field with this key already exists for that scope. Use a different name.")
        cleaned["key"] = key
        ftype = cleaned.get("field_type")
        options = catalog.parse_options(cleaned.get("options"))
        if ftype == "select" and len(options) < 2:
            self.add_error("options", "A dropdown needs at least two options (one per line).")
        cleaned["options"] = "\n".join(options) if ftype == "select" else ""
        col = " ".join((cleaned.get("sheet_column") or "").split())
        if col in catalog.COMMON_HEADERS:
            self.add_error("sheet_column", "That column is a standard lead column and cannot be used here.")
        cleaned["sheet_column"] = col
        return cleaned


def _ctx(**extra):
    return {"active_page": "settings", **extra}


@permission_required("requirements_manage")
def requirements_admin(request):
    show_off = request.GET.get("all") == "1"
    cats = RequirementCategory.objects.annotate(
        lead_count=Count("leads", distinct=True)).order_by("sort_order", "id")
    blocks = []
    cat_page, cat_qs = filters.pager(request, cats)     # 10 categories per page
    for cat in cat_page.object_list:
        reqs = cat.requirements.annotate(
            lead_count=Count("leads", distinct=True),
            field_count=Count("fields", filter=Q(fields__is_active=True), distinct=True)).order_by("sort_order", "id")
        if not show_off:
            reqs = reqs.filter(is_active=True)
        fields = cat.fields.select_related("requirement").order_by("sort_order", "id")
        if not show_off:
            fields = fields.filter(is_active=True)
        blocks.append({"category": cat, "requirements": list(reqs), "fields": list(fields)})
    unlinked = Lead.objects.filter(requirement_ref__isnull=True).exclude(requirement="").count()
    return render(request, "settings_requirements.html", _ctx(blocks=blocks, show_off=show_off, unlinked=unlinked, page=cat_page, querystring=cat_qs))


def _form_page(request, form, title, back, extra=None):
    return render(request, "settings_requirement_form.html", _ctx(form=form, title=title, back=back, **(extra or {})))


@permission_required("requirements_manage")
@require_http_methods(["GET", "POST"])
def category_edit(request, pk=None):
    obj = get_object_or_404(RequirementCategory, pk=pk) if pk else None
    form = CategoryForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        services.log_audit(request.user, "requirement_category_saved", f"Requirement category {'updated' if obj else 'created'}: {saved.name}",
                           {"key": saved.key, "tab": saved.sheet_tab, "active": saved.is_active}, "requirement_category", saved.pk)
        messages.success(request, f"Category “{saved.name}” saved.")
        return redirect("requirements_admin")
    return _form_page(request, form, "Edit category" if obj else "New category", "requirements_admin")


@permission_required("requirements_manage")
@require_http_methods(["GET", "POST"])
def requirement_edit(request, pk=None):
    obj = get_object_or_404(Requirement, pk=pk) if pk else None
    initial = {}
    if not obj and request.GET.get("category"):
        initial["category"] = request.GET.get("category")
    form = RequirementForm(request.POST or None, instance=obj, initial=initial)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        services.log_audit(request.user, "requirement_saved", f"Requirement {'updated' if obj else 'created'}: {saved.name}",
                           {"category": saved.category.name, "active": saved.is_active}, "requirement", saved.pk)
        messages.success(request, f"Requirement “{saved.name}” saved.")
        return redirect("requirements_admin")
    return _form_page(request, form, "Edit requirement" if obj else "New requirement", "requirements_admin")


@permission_required("requirements_manage")
@require_http_methods(["GET", "POST"])
def field_edit(request, pk=None):
    obj = get_object_or_404(RequirementField, pk=pk) if pk else None
    initial = {}
    if not obj:
        for k in ("category", "requirement"):
            if request.GET.get(k):
                initial[k] = request.GET.get(k)
    form = FieldForm(request.POST or None, instance=obj, initial=initial)
    if request.method == "POST" and form.is_valid():
        saved = form.save(commit=False)
        saved.key = form.cleaned_data["key"]
        saved.save()
        services.log_audit(request.user, "requirement_field_saved", f"Form field {'updated' if obj else 'created'}: {saved.label}",
                           {"category": saved.category.name, "type": saved.field_type, "required": saved.required}, "requirement_field", saved.pk)
        messages.success(request, f"Field “{saved.label}” saved. It applies to new and edited leads straight away.")
        return redirect("requirements_admin")
    return _form_page(request, form, "Edit form field" if obj else "New form field", "requirements_admin")


@permission_required("requirements_manage")
@require_POST
def toggle_active(request, kind, pk):
    model = {"category": RequirementCategory, "requirement": Requirement, "field": RequirementField}.get(kind)
    if model is None:
        messages.error(request, "Unknown item.")
        return redirect("requirements_admin")
    obj = get_object_or_404(model, pk=pk)
    obj.is_active = not obj.is_active
    obj.save(update_fields=["is_active", "updated_at"])
    label = getattr(obj, "name", None) or obj.label
    services.log_audit(request.user, f"requirement_{kind}_toggled", f"{kind.title()} {'enabled' if obj.is_active else 'disabled'}: {label}",
                       {"active": obj.is_active}, f"requirement_{kind}" if kind != "requirement" else "requirement", obj.pk)
    messages.success(request, f"“{label}” {'enabled' if obj.is_active else 'disabled'}. Existing leads keep their saved details.")
    return redirect("requirements_admin")


@permission_required("requirements_manage")
@require_POST
def field_delete(request, pk):
    obj = get_object_or_404(RequirementField, pk=pk)
    label = obj.label
    obj.delete()
    services.log_audit(request.user, "requirement_field_deleted", f"Form field deleted: {label}", {}, "requirement_field", pk)
    messages.success(request, f"Field “{label}” deleted. Answers already saved on leads are kept.")
    return redirect("requirements_admin")
