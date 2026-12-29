"""Lifecycle of documents owned by Dinext."""

from functools import partial

import frappe
from frappe import _
from frappe.model.delete_doc import get_dynamic_linked_docs, get_linked_docs
from frappe.query_builder.functions import Coalesce
from frappe.utils import cint, now_datetime

from dinext_dms import constants as c, revision_tags
from dinext_dms.access import document_allowed, roles
from dinext_dms.catalog import related_constraints, revision_view
from dinext_dms.console_models import TrashCatalogFormInput, TrashCatalogResponse, TrashedDocument, TrashedRevision
from dinext_dms.console_settings import page_size
from dinext_dms.file_markers import refresh_registered_sources
from dinext_dms.revisions import _enqueue_index_update
from dinext_dms.scope_access import Access, scope_level
from dinext_dms.storage import remove_blob
from dinext_dms.versions import version_fields, version_filters

_ACTIVE_ROUNDS = ("Open", "Stalled", "Finalizing", "Conflicted")


def can_manage_lifecycle(parent, user, *, allow_deleted=False):
    if not document_allowed(parent, user, "edit", allow_deleted=allow_deleted):
        return False
    user_roles = roles(user)
    revisions = frappe.get_all(c.REVISION, filters={"document": parent.name},
                               fields=["category", "folder"], limit_page_length=0)
    return all(scope_level(row.category or parent.category, row.folder, user, user_roles) == Access.FULL
               for row in revisions)


def _locked(document, *, deleted):
    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    if not can_manage_lifecycle(parent, frappe.session.user, allow_deleted=deleted):
        frappe.throw(_("You do not have access to this document."), frappe.PermissionError)
    if bool(parent.is_deleted) != deleted:
        frappe.throw(_("The document has already changed. Refresh the console."))
    return parent


def _revisions(document):
    return frappe.db.get_values(
        c.REVISION, {"document": document},
        ["name", "workflow_state", "review_requested", "approval_outcome", "publication_status",
         "sealed_at", "docstatus", "source_evidence"],
        as_dict=True, for_update=True,
    )


def _workflow_sources(document, revisions):
    yield {"reference_doctype": c.DOCUMENT, "reference_name": document}
    if revisions:
        yield {"reference_doctype": c.REVISION, "reference_name": ("in", [row.name for row in revisions])}


def _workflow_task(document, revisions, *, active=False):
    tasks = frappe.qb.DocType("Workflow Task")
    for filters in _workflow_sources(document, revisions):
        if active:
            filters["round_status"] = ("in", _ACTIVE_ROUNDS)
        query = frappe.qb.get_query("Workflow Task", fields=["name"], filters=filters).limit(1).for_update()
        if active and filters["reference_doctype"] == c.REVISION:
            # The initial action offers to start acknowledgment. No recipients are waiting yet.
            workflow = frappe.qb.DocType("Workflow")
            initial = frappe.qb.DocType("Workflow Document State")
            process = frappe.qb.DocType("Workflow Process")
            acknowledgment = (
                frappe.qb.from_(workflow).join(initial).on(initial.parent == workflow.name).select(workflow.name)
                .where((workflow.document_type == c.REVISION) & (workflow.workflow_state_field == c.ACK_STATE))
                .where((initial.idx == 1) & (initial.state == tasks.workflow_state))
            )
            running = frappe.qb.from_(process).select(process.name).where(process.status == "Running")
            query = query.where(Coalesce(tasks.workflow, "").notin(acknowledgment) | tasks.workflow_process.isin(running))
        if query.run():
            return True
    return False


@frappe.whitelist(methods=["GET"])
def list_trashed(start=0, query="", filters=None) -> TrashCatalogResponse:
    """List deleted documents that the current user can manage."""
    from dinext_dms.console import _available, _can_use_console, _filters, _tag_options

    size = page_size()
    form_input: TrashCatalogFormInput = {"start": start, "query": query, "filters": filters}
    selected = _filters(form_input.get("filters"))
    can_use = _can_use_console()
    if not _available(selected, _tag_options() if can_use else [], can_use=can_use):
        return {"items": [], "next": None, "page_size": size, "unavailable": True}
    requested = {c.OWNER_FIELD: c.PROVIDER, "is_deleted": 1}
    companies, references = related_constraints(selected["related_records"])
    if references is not None:
        if not references:
            return {"items": [], "next": None, "page_size": size}
        requested["name"] = ("in", list(references))
    if companies:
        requested[c.COMPANY] = ("in", companies)
    if selected["categories"]:
        requested["category"] = ("in", selected["categories"])
    tags = set(selected["tags"])
    user = frappe.session.user
    start = max(0, cint(form_input.get("start")))
    needle = str(selected["query"] or form_input.get("query") or "").strip().casefold()[:180]
    cursor = 0
    visible = 0
    items: list[TrashedRevision | TrashedDocument] = []
    while names := frappe.get_all(
        c.DOCUMENT, filters=requested,
        pluck="name", order_by="deleted_at desc, name desc", start=cursor, limit=100,
    ):
        for name in names:
            parent = frappe.get_doc(c.DOCUMENT, name)
            if not can_manage_lifecycle(parent, user, allow_deleted=True):
                continue
            revision = parent.get(c.EFFECTIVE) or parent.get(c.WORKING)
            if not revision_tags.matches(revision, tags):
                continue
            if needle and needle not in f"{parent.title} {parent.name}".casefold():
                continue
            visible += 1
            if visible <= start:
                continue
            if len(items) == size:
                return {"items": items, "next": start + len(items), "page_size": size}
            item = revision_view(frappe.get_doc(c.REVISION, revision)) if revision else {
                "name": name, "title": parent.title, "document": name,
            }
            items.append({
                **item, "category": parent.category, "deleted_at": parent.deleted_at,
                "can_purge": user == "Administrator" and not parent.get(c.EFFECTIVE)
                and not parent.get(c.TARGET_DOCTYPE),
            })
        cursor += len(names)
    return {"items": items, "next": None, "page_size": size}


@frappe.whitelist(methods=["POST"])
def move_to_trash(document: str):
    parent = _locked(document, deleted=False)
    revisions = _revisions(document)
    if any(r.review_requested or (r.workflow_state == c.PENDING and not r.approval_outcome and not r.publication_status)
           for r in revisions) or _workflow_task(document, revisions, active=True):
        frappe.throw(_("Finish the open approval or acknowledgment before moving this document to trash."))
    frappe.db.set_value(c.DOCUMENT, parent.name, {
        "is_deleted": 1, "deleted_at": now_datetime(), "deleted_by": frappe.session.user,
    })
    from dinext_dms.sharing import revoke_for_trash

    revoke_for_trash(parent)


@frappe.whitelist(methods=["POST"])
def restore(document: str):
    from dinext_dms.tagging import enqueue_revision_tags

    parent = _locked(document, deleted=True)
    frappe.db.set_value(c.DOCUMENT, document, {"is_deleted": 0, "deleted_at": None, "deleted_by": None})
    enqueue_revision_tags(document)
    if revision := parent.get(c.EFFECTIVE):
        _enqueue_index_update(revision)


def _delete_blobs(versions):
    for row in versions:
        remove_blob(row.name, "original", row.file_checksum)
        if row.preview_checksum:
            remove_blob(row.name, "preview", row.preview_checksum)


def _disposable_contexts(document, revisions):
    contexts = []
    for filters in _workflow_sources(document, revisions):
        if frappe.db.get_value("Workflow Process", filters, "name", for_update=True):
            return None
        rows = frappe.db.get_values(
            "Workflow Document Context", filters,
            ["name", "active_process", "last_process", "routing_error", "error_workflow"],
            as_dict=True, for_update=True,
        )
        if any(row.active_process or row.last_process or row.routing_error or row.error_workflow for row in rows):
            return None
        contexts.extend(row.name for row in rows)
    return contexts


def _referenced(parent, revisions, versions, contexts):
    if parent.get(c.TARGET_DOCTYPE) or parent.get(c.EFFECTIVE) or _workflow_task(parent.name, revisions):
        return True
    if any(frappe.db.exists(doctype, {"document": parent.name})
           for doctype in (c.REFERENCE, "Document Link", "Document Share Link")):
        return True
    targets = {(c.DOCUMENT, parent.name)}
    targets.update((c.REVISION, row.name) for row in revisions)
    targets.update((c.VERSION, row.name) for row in versions)
    removed = targets | {("Workflow Document Context", name) for name in contexts}
    removed.update((c.REVISION_TAG, name) for name in frappe.get_all(
        c.REVISION_TAG, filters={"revision": ("in", [row.name for row in revisions])}, pluck="name",
    ))
    for doctype, name in targets:
        if any(frappe.db.exists(reference, filters) for reference, filters in (
            ("File", {"attached_to_doctype": doctype, "attached_to_name": name}),
            ("DocShare", {"share_doctype": doctype, "share_name": name}),
            ("Dynamic Link", {"link_doctype": doctype, "link_name": name}),
        )):
            return True
        doc = parent if doctype == c.DOCUMENT else frappe.get_doc(doctype, name)
        for link in get_linked_docs(doc) + get_dynamic_linked_docs(doc):
            if (link["reference_doctype"], link["reference_docname"]) not in removed:
                return True
    return False


@frappe.whitelist(methods=["POST"])
def purge(document: str):
    if frappe.session.user != "Administrator":
        frappe.throw(_("Only Administrator can permanently remove a draft."), frappe.PermissionError)
    parent = _locked(document, deleted=True)
    revisions = _revisions(document)
    versions = frappe.db.get_values(
        c.VERSION, version_filters(document), version_fields("name", "file_checksum", "preview_checksum"),
        as_dict=True, for_update=True,
    )
    contexts = _disposable_contexts(document, revisions)
    if (
        not revisions
        or any(r.sealed_at or r.docstatus or r.workflow_state not in {c.DRAFT, c.WITHDRAWN} for r in revisions)
        or contexts is None
        or _referenced(parent, revisions, versions, contexts)
    ):
        frappe.throw(_("Only drafts without references, sealed revisions or Workflow history can be removed."))
    if contexts:
        frappe.db.delete("Workflow Document Context", {"name": ("in", contexts)})
    frappe.db.delete(c.TAG_LINK, {"parent": document, "parenttype": c.DOCUMENT, "parentfield": c.TAGS_FIELD})
    frappe.db.delete(c.REVISION_TAG, {"revision": ("in", [row.name for row in revisions])})
    frappe.db.delete(c.VERSION, version_filters(document))
    frappe.db.delete(c.REVISION, {"document": document})
    frappe.db.delete(c.DOCUMENT, {"name": document, c.OWNER_FIELD: c.PROVIDER})
    # This purge deletes revision rows directly, without invoking their after_delete hook.
    refresh_registered_sources(revisions)
    frappe.db.after_commit.add(partial(_delete_blobs, versions))
