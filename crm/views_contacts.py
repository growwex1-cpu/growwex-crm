"""Contacts module + shared bulk-action / export endpoints for leads and contacts."""
import datetime
import logging

import secrets

from django.contrib.auth import get_user_model
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Count
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.utils.http import url_has_allowed_host_and_scheme
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from tenancy.access import org_users

from .models import AuditLog
from .quick_add import embeddable
from . import access, cache_utils, deferred, exports, filters, followups as fu_rules, jobs, list_rows, services
from .datefmt import parse_ddmmyyyy
from .decorators import active_account_required, admin_required, permission_required
from .forms import ContactForm
from .models import AssignmentHistory, BackgroundJob, Contact, ImportBatch, Lead, Segment, normalize_phone, user_label
from .ops.limits import limit_concurrency


# ------------------------------------------------------------------ contacts list / detail
def _batch_options(user):
    """
    Import batches (max 100, newest first) that contain at least one contact this user may see - option labels for
    the "Import batch" filter. Cached 60 s per user (and dropped when an import runs in this process); it carries
    no contact data, only batch ids/codes.
    """
    def produce():
        visible = access.visible_contacts(user)
        return list(ImportBatch.objects.filter(pk__in=visible.exclude(import_batch=None).values("import_batch")[:1000])
                    .order_by("-created_at")[:100])

    return cache_utils.cached("contact_batches", (user.pk, access.is_admin(user)), 60, produce)


def _bulk_perms(user, kind):
    """Which bulk-bar options to offer. Cosmetic only: bulk_action re-checks every one on the server."""
    return {a: access.can_bulk(user, a, kind) for a in ("assign", "delete", "add_to_segment", "remove_from_segment", "transfer", "status", "followup")}


def _contact_source_options(user):
    """Distinct contact sources (max 100) for the filter dropdown. See views.lead_source_options for why order_by is explicit."""
    from .settings_store import get_bool

    def produce():
        return list(access.visible_contacts(user).exclude(source="").order_by("source")
                    .values_list("source", flat=True).distinct()[:100])

    return cache_utils.cached("contact_sources", (user.pk, get_bool("referrer_keeps_access")), 300, produce)


@permission_required("contacts_view", "contacts_view_all")
def contacts_list(request):
    user = request.user
    admin = access.is_admin(user)
    qs = filters.filter_contacts(
        access.visible_contacts(user).select_related("reference_by", "current_assigned_to", "import_batch").prefetch_related("segments"), request.GET)
    page = filters.paginate(request, qs)
    if admin:
        deletable_ids = {c.pk for c in page.object_list}
    else:
        deletable_ids = {c.pk for c in page.object_list if access.can_delete_contact(user, c)}
    if list_rows.wants_rows(request):        # 'Load more': just the next rows (same filters / sort / permissions)
        back = filters.querystring_without(request, "page", "rows")
        return list_rows.rows_response(request, page, "contacts/_contact_rows.html", {
            "contacts": page.object_list, "deletable_ids": deletable_ids,
            "next_url": request.path + (f"?{back}" if back else "")})
    staff = list(services.active_staff())  # one query, shared by the filter dropdowns and the bulk bar
    return render(request, "contacts/contact_list.html", {
        "page": page, "contacts": page.object_list, "total_count": page.paginator.count,
        "deletable_ids": deletable_ids,
        "staff_members": staff if admin else [],
        "bulk_staff": staff,
        "status_choices": Contact.STATUS_CHOICES,
        "batches": _batch_options(user),
        "segments": Segment.objects.filter(is_active=True).order_by("name"),
        "sources": _contact_source_options(user),
        "querystring": filters.querystring_without(request, "page"),
        "is_admin_view": admin, "can_export": access.can_export(user, "contact"),
        "bulk_perms": _bulk_perms(user, "contact"),
        "can_manage_segments": access.can_manage_segments(user),
        "active_page": "contacts", "GET": request.GET, "next_url": request.get_full_path(),
        "has_filters": any(k for k in request.GET if k not in ("page", "per_page", "sort")),
    })


@permission_required("contacts_view", "contacts_view_all")
def contact_detail(request, contact_id):
    contact = access.get_visible_contact_or_404(request.user, contact_id)
    admin = access.is_admin(request.user)
    return render(request, "contacts/contact_detail.html", {
        # assignment history + activity timeline load on demand (contact_lazy_panel) - not on every page view
        "contact": contact, "leads": contact.leads.all(),
        "can_edit": access.can_edit_contact(request.user, contact),
        "can_delete": access.can_delete_contact(request.user, contact),
        "staff_members": services.active_staff() if admin else [],
        "can_manage_segments": access.can_manage_segments(request.user),
        "all_segments": Segment.objects.filter(is_active=True).order_by("name") if access.can_manage_segments(request.user) else [],
        "status_choices": Contact.STATUS_CHOICES, "active_page": "contacts", "is_admin_view": admin,
    })


_CONTACT_PANELS = {
    "history": ("partials/lazy/contact_history.html", lambda c: c.assignment_history.all().order_by("-created_at", "-id")),
    "timeline": ("partials/lazy/contact_timeline.html", lambda c: c.activities.all().order_by("-created_at", "-id")),
}


@permission_required("contacts_view", "contacts_view_all")
def contact_lazy_panel(request, contact_id, panel):
    """HTML fragment for one secondary panel of the contact page. Same authorisation as contact_detail."""
    if panel not in _CONTACT_PANELS:
        raise Http404("Unknown panel")
    contact = access.get_visible_contact_or_404(request.user, contact_id)
    template, rows = _CONTACT_PANELS[panel]
    page = filters.paginate(request, rows(contact))       # 10 rows per fragment page
    resp = render(request, template, {"rows": list(page.object_list), "page": page, "contact": contact})
    resp["Cache-Control"] = "private, no-store"
    return resp


@permission_required("contacts_view", "contacts_view_all")
def contact_action(request, contact_id):
    if request.method != "POST":
        return redirect("contact_detail", contact_id=contact_id)
    contact = access.get_visible_contact_or_404(request.user, contact_id)
    user, action = request.user, request.POST.get("action")
    back = redirect("contact_detail", contact_id=contact.pk)

    if action == "assign":  # the full Assign control: admin, or Assign + Edit-any-contact
        if not access.can_assign_others(user, "contact"):
            raise PermissionDenied("You don't have permission to assign contacts.")
        target = services.active_staff().filter(pk=request.POST.get("to_user") or 0).first()
        try:
            services.assign_contact(contact, target, user,
                                    action=AssignmentHistory.ACTION_REASSIGN if contact.current_assigned_to_id else AssignmentHistory.ACTION_ASSIGN,
                                    reason=request.POST.get("reason", ""))
            messages.success(request, "Contact assignment updated.")
        except services.AssignmentError as exc:
            messages.error(request, str(exc))
        return back

    if not access.can_edit_contact(user, contact):
        raise PermissionDenied("You can't change this contact.")

    if action == "update":
        status = request.POST.get("status")
        old = contact.status
        if status in dict(Contact.STATUS_CHOICES) and status != Contact.STATUS_CONVERTED:
            contact.status = status
        contact.notes = request.POST.get("notes", "")[:2000]
        raw_date = request.POST.get("next_followup_date", "")
        raw_time = request.POST.get("next_followup_time", "")
        try:
            new_date = parse_ddmmyyyy(raw_date, required=False)
            new_time = datetime.time.fromisoformat(raw_time) if raw_time else None
        except ValueError:
            messages.error(request, "Enter a valid follow-up date (DD/MM/YYYY) and time.")
            return back
        # Editing status/notes with the follow-up fields unchanged must not reopen a completed follow-up.
        fu_rules.apply_schedule(contact, new_date, new_time)
        contact.followup_notes = request.POST.get("followup_notes", "")[:1000]
        if contact.status != Contact.STATUS_NEW and old == Contact.STATUS_NEW:
            contact.last_contacted = timezone.now()
        contact.save()
        if old != contact.status:
            services.log_activity(user, "status", f"Status changed: {dict(Contact.STATUS_CHOICES)[old]} → {contact.get_status_display()}", contact=contact)
        messages.success(request, "Contact updated.")
    elif action == "log_call":
        contact.last_contacted = timezone.now()
        if contact.status == Contact.STATUS_NEW:
            contact.status = Contact.STATUS_CONTACTED
        contact.save()
        services.log_activity(user, "call", "Call completed", contact=contact)
        messages.success(request, "Call logged.")
    elif action == "followup_done":
        # Same atomic, audited completion as Leads and the dashboard / Follow-ups page (crm/followups.py).
        if not access.has_perm(user, "followups_complete"):
            raise PermissionDenied("You don't have permission to complete follow-ups.")
        fu_rules.flash(request, fu_rules.complete(contact, user))
    return back


@permission_required("contacts_view", "contacts_view_all")
def contact_delete(request, contact_id):
    """
    Single-contact delete. GET never deletes anything — only a CSRF-protected
    POST does, and only after the confirmation modal on the calling page.
    Deleting a Contact never touches its converted Lead(s) or call history
    (both are SET_NULL on this FK) — only the contact record itself, its own
    segment memberships, and its own assignment/activity history go with it.
    """
    contact = access.get_visible_contact_or_404(request.user, contact_id)
    if not access.can_delete_contact(request.user, contact):
        raise PermissionDenied("You can't delete this contact.")
    if request.method != "POST":
        return redirect("contact_detail", contact_id=contact.pk)

    name, pk = contact.name, contact.pk
    next_url = request.POST.get("next") or ""
    # Real DELETE. Lead.contact is SET_NULL, so a converted Lead survives (detached); the
    # contact's own history rows / segment memberships go with it. Audit commits with it.
    with transaction.atomic():
        lead_ids = list(contact.leads.values_list("pk", flat=True))
        contact.delete()
        services.log_audit(request.user, "contact_deleted", f"Contact deleted permanently: {name}",
                           {"contact_id": pk, "name": name, "import_batch_id": contact.import_batch_id,
                            "leads_kept_detached": lead_ids}, "contact", pk)
    messages.success(request, f"{name} was permanently deleted." + (" Their lead was kept." if lead_ids else ""))
    # startswith("/") alone would accept protocol-relative "//evil.example"; validate the host and scheme properly.
    if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return redirect(next_url)
    return redirect("contacts")


# ------------------------------------------------------------------ add / edit (manual, single contact)
@embeddable
@permission_required("contacts_create")
def contact_create(request):
    """
    Manual "+ Add Contact" — the counterpart to bulk import for the rare
    one-off contact a staff member wants to save by hand. A plain staff
    member always ends up owning what they create (reference_by = them,
    assigned to them); an admin may hand it straight to another staff
    member instead.
    """
    admin = access.can_assign_others(request.user, "contact")  # may hand the new contact to someone else
    duplicate = None
    if request.method == "POST":
        form = ContactForm(request.POST)
        assignee = None
        if admin:
            to_user_id = request.POST.get("current_assigned_to")
            if to_user_id and to_user_id.isdigit():
                assignee = services.active_staff().filter(pk=to_user_id).first()
        if form.is_valid():
            phone_norm = normalize_phone(form.cleaned_data.get("phone", ""))
            if phone_norm and request.POST.get("confirmed") != "1":
                duplicate = Contact.objects.filter(phone_normalized=phone_norm).first()
            if duplicate:
                duplicate.visible = access.visible_contacts(request.user).filter(pk=duplicate.pk).exists()
                shown = f": {duplicate.name}" if duplicate.visible else " (owned by someone else)"
                messages.warning(request, f"A contact with this phone number already exists{shown}.")
            else:
              token = request.POST.get("create_token", "")[:64]
              with transaction.atomic():
                # One submit = one contact: lock this user's row, then look for this form's token in the audit trail.
                get_user_model().objects.select_for_update().filter(pk=request.user.pk).first()
                earlier = AuditLog.objects.filter(actor=request.user, action="contact_created",
                                                  details__token=token).first() if token else None
                if earlier:
                    return redirect("contact_detail", contact_id=int(earlier.target_id))
                contact = form.save(commit=False)
                contact.created_by = request.user
                contact.reference_by = request.user
                contact.current_assigned_to = assignee or request.user
                contact.original_assigned_to = contact.current_assigned_to
                contact.save()
                if contact.current_assigned_to:
                    AssignmentHistory.objects.create(
                        contact=contact, action=AssignmentHistory.ACTION_ASSIGN, to_user=contact.current_assigned_to,
                        to_name=user_label(contact.current_assigned_to), changed_by=request.user,
                        changed_by_name=user_label(request.user), reason="Contact created")
                services.log_activity(request.user, "created", "Contact created manually", contact=contact)
                services.log_audit(request.user, "contact_created", f"Contact created: {contact.name}", {"token": token} if token else {}, "contact", contact.pk)
                messages.success(request, f"{contact.name} was added.")
                return redirect("contact_detail", contact_id=contact.pk)
    else:
        form = ContactForm()
    return render(request, "contacts/contact_form.html", {
        "form": form, "mode": "create", "is_admin_view": admin, "duplicate": duplicate,
        "staff_members": services.active_staff() if admin else [], "active_page": "contacts",
        "create_token": request.POST.get("create_token") or secrets.token_urlsafe(24),
    })


@permission_required("contacts_view", "contacts_view_all")
def contact_edit(request, contact_id):
    contact = access.get_visible_contact_or_404(request.user, contact_id)
    if not access.can_edit_contact(request.user, contact):
        raise PermissionDenied("You can't edit this contact.")
    admin = access.is_admin(request.user)
    if request.method == "POST":
        form = ContactForm(request.POST, instance=contact)
        if form.is_valid():
            linked_lead = None
            with transaction.atomic():
                form.save()
                try:
                    # Already-converted Contact: update its EXISTING Lead (same Lead ID) and re-sync
                    # the SAME Google Sheet row. Never creates a Lead / a new Lead ID / a new row.
                    with transaction.atomic():
                        linked_lead = services.propagate_contact_to_lead(contact, form.changed_data, request.user)
                except Exception:  # noqa: BLE001 - the Contact save must succeed regardless
                    logging.getLogger("crm.n8n").exception("Could not update the lead linked to contact %s", contact.pk)
            services.log_activity(request.user, "edited", "Contact details updated", contact=contact)
            services.log_audit(request.user, "contact_edited", f"Contact edited: {contact.name}", {}, "contact", contact.pk)
            messages.success(request, "Contact updated." if linked_lead is None else
                             f"Contact updated. Linked lead {linked_lead.display_id} was updated and its automation sync queued.")
            return redirect("contact_detail", contact_id=contact.pk)
    else:
        form = ContactForm(instance=contact)
    return render(request, "contacts/contact_form.html", {
        "form": form, "mode": "edit", "contact": contact, "is_admin_view": admin,
        "staff_members": services.active_staff() if admin else [], "active_page": "contacts",
    })


# ------------------------------------------------------------------ export
def _export(request, model_name):
    if not access.can_export(request.user, model_name):
        raise PermissionDenied("Export is not enabled for your role.")
    fmt = "xlsx" if request.GET.get("format") == "xlsx" else "csv"
    if deferred.should_defer(request):
        # The server is under pressure: queue the export durably instead of building it now (crm/deferred.py).
        job, reason = deferred.enqueue(request.user, model_name, fmt, request.GET.urlencode())
        if job is None:
            resp = HttpResponse(f"{reason} Please try again in a minute.", status=503, content_type="text/plain")
            resp["Retry-After"] = "60"
            return resp
        messages.info(request, "The server is busy, so your export was queued. It will be ready on this page shortly.")
        return redirect("job_detail", job_id=job.pk)
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
    if model_name == "lead":
        qs = filters.filter_leads(access.visible_leads(request.user).select_related("reference_by", "assigned_to"), request.GET, user=request.user)
        resp = exports.export_queryset(qs, exports.lead_columns(), fmt, f"growwex-leads-{stamp}")
    else:
        qs = filters.filter_contacts(access.visible_contacts(request.user).select_related("reference_by", "current_assigned_to", "import_batch"), request.GET)
        resp = exports.export_queryset(qs, exports.contact_columns(), fmt, f"growwex-contacts-{stamp}")
    services.log_audit(request.user, "export", f"{model_name.title()} export ({fmt})",
                       {"query": request.GET.urlencode()[:300]}, model_name)
    return resp


@active_account_required
@limit_concurrency("export")
def leads_export(request):
    return _export(request, "lead")


@active_account_required
@limit_concurrency("export")
def contacts_export(request):
    return _export(request, "contact")


# ------------------------------------------------------------------ bulk actions (leads + contacts)
STAFF_ACTIONS = {"status", "followup", "transfer"}
ADMIN_ACTIONS = STAFF_ACTIONS | {"assign", "reassign", "delete", "add_to_segment", "remove_from_segment"}
CONTACT_ONLY_ACTIONS = {"add_to_segment", "remove_from_segment"}  # segments are a Contact concept, not a Lead one
ACTION_LABELS = {
    "assign": "assign", "reassign": "reassign", "transfer": "transfer", "status": "change the status of",
    "followup": "set a follow-up on", "delete": "permanently delete", "add_to_segment": "add to a segment",
    "remove_from_segment": "remove from the segment",
}


def _scope_from_post(request):
    kind = request.POST.get("scope_type")
    if kind == "filter":
        return {"type": "filter", "query": request.POST.get("query", "")}
    if kind == "batch":
        return {"type": "batch", "batch_id": int(request.POST.get("batch_id") or 0),
                "only_unassigned": request.POST.get("only_unassigned") == "1"}
    return {"type": "ids", "ids": [i for i in request.POST.getlist("ids") if i.isdigit()][:5000]}


@active_account_required
def bulk_action(request, model_name):
    """
    Two-step flow: POST (build + validate) -> confirmation page showing exact
    counts -> POST with confirmed=1 -> job. Every step re-derives the records
    from the acting user's authorized set, so nothing here can reach data the
    user isn't allowed to see.
    """
    if request.method != "POST" or model_name not in ("lead", "contact"):
        raise Http404
    user = request.user
    action = request.POST.get("action", "")
    if action not in ADMIN_ACTIONS:
        raise PermissionDenied("This bulk action isn't available to you.")
    if action in CONTACT_ONLY_ACTIONS and model_name != "contact":
        raise Http404
    if not access.can_bulk(user, action, model_name):  # per-action permission (also re-checked when the job runs)
        raise PermissionDenied("You don't have permission for this bulk action.")
    admin = access.can_edit_all(user, model_name)  # may act on records owned by others / use batch scope / multi-staff splits
    model = jobs.MODELS[model_name]
    scope = _scope_from_post(request)
    if scope["type"] == "batch" and not admin:
        raise PermissionDenied("Batch operations are for admins.")

    params = {"model": model_name, "scope": scope, "reason": request.POST.get("reason", "")[:300]}
    problems = []
    if action in ("assign", "reassign", "transfer"):
        method = request.POST.get("method", "one")
        staff_ids = [int(i) for i in request.POST.getlist("staff_ids") if i.isdigit()]
        if not admin:
            method = "one"
            staff_ids = staff_ids[:1]
        if method == "one" and not staff_ids and request.POST.get("to_user", "").isdigit():
            staff_ids = [int(request.POST["to_user"])]
        params.update({"method": method, "staff_ids": staff_ids,
                       "counts": {k[6:]: v for k, v in request.POST.items() if k.startswith("count_")},
                       "percents": {k[8:]: v for k, v in request.POST.items() if k.startswith("percent_")}})
        if not staff_ids:
            problems.append("Choose at least one staff member.")
        elif method == "one":
            params["staff_ids"] = staff_ids[:1]
    elif action == "status":
        valid = dict(model.STATUS_CHOICES)
        if request.POST.get("status") not in valid:
            problems.append("Choose a valid status.")
        params["status"] = request.POST.get("status")
    elif action == "followup":
        try:
            due = parse_ddmmyyyy(request.POST.get("date", ""))
        except ValueError:
            problems.append("Enter a valid follow-up date (DD/MM/YYYY).")
        else:
            params["date"] = due.isoformat()
        params.update({"time": request.POST.get("time", ""), "notes": request.POST.get("notes", "")[:1000]})
    elif action == "add_to_segment":
        new_name = request.POST.get("new_segment", "").strip()
        segment = None
        if new_name:
            segment = Segment.objects.filter(name__iexact=new_name).first()  # resolved for real on confirm
            params["new_segment"] = new_name[:150]
        elif request.POST.get("segment_id", "").isdigit():
            segment = Segment.objects.filter(pk=int(request.POST["segment_id"])).first()
        if not segment and not new_name:
            problems.append("Choose a segment, or name a new one to create.")
        params["segment_id"] = segment.pk if segment else None
        params["segment_name"] = segment.name if segment else new_name
    elif action == "remove_from_segment":
        segment = Segment.objects.filter(pk=request.POST.get("segment_id") or 0).first()
        if not segment:
            problems.append("That segment could not be found.")
        params["segment_id"] = segment.pk if segment else None
        params["segment_name"] = segment.name if segment else ""

    qs = jobs.owned_only(model, jobs.resolve_queryset(model_name, user, scope), user)
    count = qs.count()
    if count == 0:
        problems.append("No matching records — nothing to do.")
    if scope["type"] == "filter" and request.POST.get("expected_count", "").isdigit() and int(request.POST["expected_count"]) != count:
        problems.append("The list changed since you selected it. Please reload and try again.")
    if action in ("assign", "reassign", "transfer") and not problems:
        active_users = org_users().filter(pk__in=params["staff_ids"], staff_profile__status="active").in_bulk()  # one query
        active_ids = set(active_users)
        if len(active_ids) != len(set(params["staff_ids"])):
            problems.append("One of the selected staff members is inactive or doesn't exist.")
        try:  # dry-run so impossible plans fail BEFORE anything is changed
            staff = [active_users[i] for i in params["staff_ids"] if i in active_ids]
            services.build_plan(params["method"], list(range(count)), staff, params)
        except services.AssignmentError as exc:
            problems.append(str(exc))

    back = "all_leads" if model_name == "lead" else "contacts"
    if problems:
        for p in problems:
            messages.error(request, p)
        return redirect(back)

    if request.POST.get("confirmed") != "1":
        from_names = {}
        if action in ("assign", "reassign", "transfer"):
            field = "assigned_to" if model is Lead else "current_assigned_to"
            rows = list(qs.order_by().values(field).annotate(c=Count("id")))
            owners = org_users().filter(pk__in=[r[field] for r in rows if r[field]]).in_bulk()  # one query, not one per owner
            for row in rows:
                who = user_label(owners.get(row[field])) if row[field] else "Unassigned"
                from_names[who] = row["c"]
        to_names = [user_label(u) for u in org_users().filter(pk__in=params.get("staff_ids", []))]
        leads_linked = 0
        if action == "delete" and model is Contact:  # these Leads are kept; only Lead.contact becomes empty
            leads_linked = Lead.objects.filter(contact__in=qs).values("contact").distinct().count()
        return render(request, "bulk_confirm.html", {
            "leads_linked": leads_linked,
            "model_name": model_name, "action": action, "count": count, "params": params,
            "verb": ACTION_LABELS[action], "from_names": from_names, "to_names": to_names,
            "destructive": action == "delete", "post": request.POST, "scope": scope,
            "ids": scope.get("ids", []), "back": back, "active_page": "contacts" if model_name == "contact" else "all_leads",
        })

    if action == "add_to_segment":
        # Segment is only actually created here, on confirmed submission — never
        # on the earlier "show me the confirmation page" POST.
        if params.get("segment_id"):
            segment = Segment.objects.filter(pk=params["segment_id"]).first()
        else:
            try:
                segment = services.get_or_create_segment(params.get("new_segment", ""), user)
            except services.AssignmentError as exc:
                messages.error(request, str(exc))
                return redirect(back)
        params["segment_id"] = segment.pk
        title = f"Add {count:,} contacts to '{segment.name}'"
    elif action == "remove_from_segment":
        title = f"Remove {count:,} contacts from '{params.get('segment_name', 'segment')}'"
    else:
        title = f"{action.title()} {count:,} {model_name}s"
    job = services.new_job(action, title, count, params, user)
    services.start_job(job)
    return redirect("job_detail", job_id=job.pk)


@active_account_required
def job_detail(request, job_id):
    job = get_object_or_404(BackgroundJob, pk=job_id)
    if job.created_by_id != request.user.id and not access.is_admin(request.user):
        raise Http404
    if job.kind == "export":
        deferred.recover_stuck()
        deferred.purge_expired()
        deferred.start_if_allowed(job)       # thread mode: the waiting user's page is what gets a queued export going
        job.refresh_from_db()
    if jobs.is_stalled(job) and jobs.reap_stalled(job_id=job.pk):
        job.refresh_from_db()          # long-silent job: now recorded as failed instead of "running" forever
    stalled = jobs.is_stalled(job)
    if request.GET.get("json"):
        return JsonResponse({"status": job.status, "processed": job.processed, "total": job.total,
                             "percent": job.progress_percent, "error": job.error,
                             "result": deferred.public_result(job), "stalled": stalled})
    return render(request, "job_detail.html", {"job": job, "stalled": stalled, "active_page": "contacts",
                                               "export_ready": job.kind == "export" and deferred.read_file(job) is not None})


@active_account_required
def deferred_export_download(request, job_id):
    """Download a queued export once it is ready: only its creator or an admin, and only while the creator's
    per-kind export permission still holds (leads_export / contacts_export)."""
    job = get_object_or_404(BackgroundJob, pk=job_id, kind="export")
    if job.created_by_id != request.user.id and not access.is_admin(request.user):
        raise Http404
    kind = (job.params or {}).get("model")
    if kind not in ("lead", "contact") or not access.can_export(request.user, kind):
        raise PermissionDenied("Export is not enabled for your role.")
    found = deferred.read_file(job)
    if found is None:
        return HttpResponse("This export is not ready or has expired. Please request it again.", status=410, content_type="text/plain")
    data, filename, content_type = found
    services.log_audit(request.user, "export_downloaded", f"Prepared export downloaded ({filename})",
                       {"job_id": job.pk, "owner_id": job.created_by_id}, "export", job.pk)
    resp = HttpResponse(data, content_type=content_type)
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    resp["Cache-Control"] = "no-store"
    return resp


# ------------------------------------------------------------------ dedicated bulk-assign page (admin)
@active_account_required
def bulk_assign_page(request):
    """Distribution planner: one / equal / custom / percent / random across staff."""
    model_name = request.GET.get("model", "contact")
    if model_name not in ("lead", "contact"):
        raise Http404
    if not access.can_bulk(request.user, "assign", model_name):
        raise PermissionDenied("You don't have permission to bulk assign.")
    model = jobs.MODELS[model_name]
    scope = {"type": "filter", "query": request.GET.get("query", "")}
    batch = None
    if request.GET.get("batch_id", "").isdigit():
        batch = get_object_or_404(ImportBatch, pk=request.GET["batch_id"])
        scope = {"type": "batch", "batch_id": batch.pk, "only_unassigned": request.GET.get("only_unassigned") == "1"}
    qs = jobs.resolve_queryset(model_name, request.user, scope)
    segment = None
    if scope["type"] == "filter" and "segment=" in scope["query"] and model_name == "contact":
        seg_id = dict(pair.split("=") for pair in scope["query"].split("&") if "=" in pair).get("segment")
        segment = Segment.objects.filter(pk=seg_id).first() if seg_id and seg_id.isdigit() else None
    ctx = {
        "model_name": model_name, "scope": scope, "batch": batch, "count": qs.count(),
        "staff_members": services.active_staff(), "query": request.GET.get("query", ""),
        "only_unassigned": request.GET.get("only_unassigned") == "1",
        "active_page": "segments" if segment else "contacts", "segment": segment,
    }
    if segment:
        ctx["assigned_count"] = qs.exclude(current_assigned_to=None).count()
        ctx["unassigned_count"] = ctx["count"] - ctx["assigned_count"]
    return render(request, "assign_page.html", ctx)
