"""Permission-filtered document and business record views."""

import frappe
from frappe import _

from dinext_dms import constants as c
from dinext_dms.access import (
    allowed_category_mode,
    catalog_target_reads,
    check_target,
    company_allowed,
    document_allowed,
    require_document,
    require_revision,
    revision_allowed,
    roles,
    target_company,
)
from dinext_dms.identity import fingerprint
from dinext_dms.link_rules import check_link_target
from dinext_dms.target_records import target_creation

SCOPES = {"effective", "working", "archive", "processing_errors"}

PAGE_SIZE = 25
DOCUMENT_ORDERS = {
    "modified_desc": "modified desc, name desc",
    "modified_asc": "modified asc, name asc",
    "creation_desc": "creation desc, name desc",
}
REVISION_ORDERS = {
    "title_asc": ("title", "asc"),
    "title_desc": ("title", "desc"),
    "document_code_asc": ("document_number", "asc"),
}
SORT_OPTIONS = DOCUMENT_ORDERS.keys() | REVISION_ORDERS.keys()


def revision_view(revision):
    return {
        "name": revision.name,
        "title": revision.title,
        "document": revision.document,
        "number": revision.revision_number,
        "document_number": revision.document_number,
        "state": revision.workflow_state,
        "sealed_at": revision.sealed_at,
    }


def detail(name):
    parent = frappe.get_doc(c.DOCUMENT, name)
    require_document(parent)
    user = frappe.session.user
    history = []
    working = None
    effective = None
    for row in frappe.get_all(
        c.REVISION, filters={"document": name}, pluck="name", order_by="revision_number desc"
    ):
        item = frappe.get_doc(c.REVISION, row)
        if not revision_allowed(item, user, parent=parent):
            continue
        summary = revision_view(item)
        history.append(summary)
        if row == parent.get(c.EFFECTIVE):
            effective = summary
        if row == parent.get(c.WORKING):
            working = summary
            summary["can_submit"] = (
                item.management_mode == c.CONTROLLED
                and item.workflow_state == c.DRAFT
                and (item.owner == user or user == "Administrator")
                and document_allowed(parent, user, "edit")
            )
            summary["can_register"] = (
                item.management_mode == c.ARCHIVE
                and item.workflow_state == c.DRAFT
                and document_allowed(parent, user, "register")
            )
            summary["can_discard"] = item.workflow_state == c.DRAFT and document_allowed(parent, user, "edit")
    if not effective and not working and not history:
        frappe.throw(_("You do not have access to this document."), frappe.PermissionError)

    return {
        "name": parent.name,
        "primary_context": (
            {"doctype": parent.get(c.TARGET_DOCTYPE), "name": parent.get(c.TARGET_NAME)}
            if parent.get(c.TARGET_DOCTYPE)
            else None
        ),
        "mode": parent.get(c.MANAGEMENT_MODE),
        "company": parent.get(c.COMPANY),
        "category": parent.category,
        "effective": effective,
        "working": working,
        "history": history,
        "references": _visible_references(parent, user),
        "can_revise": not parent.get(c.WORKING) and document_allowed(parent, user, "edit"),
    }


def _visible_references(parent, user):
    references = []
    for row in frappe.get_all(
        c.REFERENCE,
        filters={"document": parent.name},
        fields=["target_doctype", "target_name", "target_creation", "revision", "relation"],
    ):
        if not check_target(row.target_doctype, row.target_name, user=user, creation=row.target_creation):
            continue
        if row.revision and not revision_allowed(
            frappe.get_doc(c.REVISION, row.revision), user, parent=parent
        ):
            continue
        references.append(
            {
                "doctype": row.target_doctype,
                "name": row.target_name,
                "revision": row.revision,
                "relation": row.relation,
            }
        )
    return references


def link(document, target_doctype, target_name, revision=None, relation="Related"):
    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    require_document(parent, "edit")
    target = check_target(target_doctype, target_name, user=frappe.session.user)
    if not target or target_company(target) not in (None, parent.get(c.COMPANY)):
        frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
    if relation not in {"Related", "Evidence"} or (relation == "Evidence" and not revision):
        frappe.throw(_("Evidence must refer to a specific revision."))
    if not revision:
        detail(document)
    else:
        pinned = frappe.get_doc(c.REVISION, revision)
        if pinned.document != document:
            frappe.throw(_("The revision does not belong to this document."), frappe.PermissionError)
        require_revision(pinned, parent=parent)
        if relation == "Evidence" and pinned.workflow_state not in {c.REGISTERED, c.APPROVED}:
            frappe.throw(_("Evidence must be registered or approved."))
    key = fingerprint([document, target_doctype, target_name, str(target_creation(target)), revision, relation])
    previous = frappe.db.get_value(c.REFERENCE, {"reference_key": key}, "name")
    if previous:
        return previous
    if not check_link_target(
        target_doctype, target_name, user=frappe.session.user, creation=target_creation(target)
    ):
        frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
    reference = frappe.get_doc(
        {
            "doctype": c.REFERENCE,
            "document": document,
            "target_doctype": target_doctype,
            "target_name": target_name,
            "target_creation": target_creation(target),
            "revision": revision,
            "relation": relation,
            "reference_key": key,
        }
    ).insert(ignore_permissions=True)
    return reference.name


def options():
    user = frappe.session.user
    user_roles = roles(user)
    categories = []
    for name in frappe.get_all(
        c.CATEGORY, filters={c.CATEGORY_MODE: ["in", c.MODES]}, pluck="name", order_by="name"
    ):
        if mode := allowed_category_mode(name, user, user_roles):
            categories.append({"name": name, "mode": mode})
    return {
        "can_create": user == "Administrator" or c.EDITOR in user_roles,
        "can_import_attachments": user == "Administrator" or {c.EDITOR, c.REGISTRAR}.issubset(user_roles),
        "categories": categories,
        "companies": [
            name
            for name in frappe.get_all("Company", pluck="name", order_by="name")
            if company_allowed(name, user)
        ],
    }


def _matching_references(doctype, name):
    target = check_target(doctype, name, user=frappe.session.user)
    if not target:
        frappe.throw(_("You do not have access to this context."), frappe.PermissionError)
    rows = frappe.get_all(
        c.REFERENCE,
        filters={"target_doctype": doctype, "target_name": name, "target_creation": target_creation(target)},
        fields=["document", "revision"],
        order_by="creation asc",
    )
    references = {}
    for row in rows:
        references.setdefault(row.document, [])
        if row.revision not in references[row.document]:
            references[row.document].append(row.revision)
    primary = frappe.get_all(
        c.DOCUMENT,
        filters={
            c.OWNER_FIELD: c.PROVIDER, c.TARGET_DOCTYPE: doctype, c.TARGET_NAME: name,
            c.TARGET_CREATION: target_creation(target),
        },
        pluck="name",
    )
    for document in primary:
        references.setdefault(document, [])
        if None not in references[document]:
            references[document].append(None)
    return references


def _personal_approval_revisions(reference_names=None):
    from dinext_common.workflow_approval.api import get_my_source_transitions, get_personal_queue

    if reference_names is not None:
        return set(get_my_source_transitions(c.REVISION, sorted(reference_names)))
    tasks = get_personal_queue({"reference_doctype": c.REVISION}, fields=("reference_name",))
    return {task.reference_name for task in tasks}


def _ordered_candidates(filters, sort_by, revision_field, start, references, pending):
    if sort_by in DOCUMENT_ORDERS:
        names = frappe.get_all(
            c.DOCUMENT, filters=filters, pluck="name", limit=100, start=start, order_by=DOCUMENT_ORDERS[sort_by]
        )
        return [(name, None) for name in names]

    document = frappe.qb.DocType(c.DOCUMENT)
    revision = frappe.qb.DocType(c.REVISION)
    # The join enumerates only revisions that could be displayed. The caller still
    # checks the actual link, personal queue selection and permission before paging.
    chosen = revision.name == document[revision_field]
    if pending is not None:
        chosen = revision.name.isin(sorted(pending))
    elif references is not None:
        pinned = {name for links in references.values() for name in links if name}
        if pinned:
            unpinned = [name for name, links in references.items() if None in links]
            chosen = revision.name.isin(sorted(pinned))
            if unpinned:
                chosen |= (revision.name == document[revision_field]) & document.name.isin(unpinned)
    field, direction = REVISION_ORDERS[sort_by]
    candidates = frappe.qb.get_query(c.DOCUMENT, fields=["name"], filters=filters).select(revision.name)
    return (
        candidates.join(revision)
        .on(revision.document == document.name)
        .where(chosen)
        .orderby(revision[field], order=frappe.qb.asc if direction == "asc" else frappe.qb.desc)
        .orderby(document.name, revision.name, order=frappe.qb.asc)
        .limit(100).offset(start)
        .run()
    )


@catalog_target_reads()
def list_documents(
    *,
    scope="effective",
    my_approvals=False,
    include_action_revision=False,
    query="",
    company=None,
    category=None,
    target_doctype=None,
    target_name=None,
    start=0,
    sort_by="modified_desc",
    categories=(),
    tags=(),
):
    from dinext_dms.storage import version_content

    if scope not in SCOPES or sort_by not in SORT_OPTIONS:
        frappe.throw(_("Unknown document filter."))
    if bool(target_doctype) != bool(target_name):
        frappe.throw(_("Select a complete business context."))
    user = frappe.session.user
    if user != "Administrator" and not roles(user).intersection(c.ROLES):
        return {"items": [], "next": None}

    references = _matching_references(target_doctype, target_name) if target_doctype else None
    filters = {
        c.OWNER_FIELD: c.PROVIDER,
        c.MANAGEMENT_MODE: c.ARCHIVE if scope == "archive" else ("in", c.MODES),
    }
    if company:
        filters[c.COMPANY] = company
    if category:
        filters["category"] = category
    elif categories:
        filters["category"] = ("in", categories)
    if references is not None:
        if not references:
            return {"items": [], "next": None}
        filters["name"] = ("in", list(references))
    pending = None
    assigned_by_document = {}
    if my_approvals:
        pending = _personal_approval_revisions()
        if not pending or scope == "archive":
            return {"items": [], "next": None}
        for row in frappe.get_all(
            c.REVISION, filters={"name": ("in", sorted(pending))}, fields=["name", "document"],
            order_by="revision_number desc, name asc",
        ):
            assigned_by_document.setdefault(row.document, []).append(row.name)
        names = assigned_by_document.keys()
        if references is not None:
            names = names & references.keys()
        if not names:
            return {"items": [], "next": None}
        filters["name"] = ("in", sorted(names))
    cursor = 0
    visible = 0
    results = []
    action_candidates = {}

    def document_page(next_start):
        if action_candidates:
            assigned = pending
            if assigned is None:
                assigned = _personal_approval_revisions(set(action_candidates.values()))
            for row in results:
                revision_name = action_candidates.get(row["document"])
                if revision_name in assigned:
                    revision = frappe.get_doc(c.REVISION, revision_name)
                    if revision.document == row["document"] and revision_allowed(revision, user):
                        row["action_revision"] = revision_name
        return {"items": results, "next": next_start}

    required_tags = set(tags)
    needle = str(query or "").strip()[:180]
    hits = {}
    if needle:
        from dinext_dms.search import TextQuery, candidate_revisions, revision_search_excerpt

        matcher = TextQuery(needle)
        if scope != "working" and not my_approvals:
            hits = {row["document"]: row for row in candidate_revisions(needle, with_snapshot=True)}
    revision_field = c.WORKING if my_approvals or scope == "working" else c.EFFECTIVE
    while rows := _ordered_candidates(filters, sort_by, revision_field, cursor, references, pending):
        for name, ordered_revision in rows:
            parent = frappe.get_doc(c.DOCUMENT, name)
            if not document_allowed(parent, user):
                continue
            if required_tags and not required_tags.issubset(row.tag for row in parent.get(c.TAGS_FIELD)):
                continue
            selected = parent.get(revision_field)
            if my_approvals:
                selected = next((
                    item for item in assigned_by_document[name]
                    if revision_allowed(frappe.get_doc(c.REVISION, item), user, parent=parent)
                ), None)
            options_ = references[name] if references is not None else [None]
            for revision_id in dict.fromkeys(pinned or selected for pinned in options_):
                if not revision_id or (ordered_revision and ordered_revision != revision_id):
                    continue
                if my_approvals and revision_id not in pending:
                    continue
                record = frappe.get_doc(c.REVISION, revision_id)
                if record.document != parent.name or not revision_allowed(record, user, parent=parent):
                    continue
                version = (
                    version_content(parent.name, record.source_version_id)
                    if scope == "processing_errors"
                    else None
                )
                if version and "Failed" not in (version["ocr_status"], version["preview_status"]):
                    continue
                snippet = None
                if needle:
                    snippet = revision_search_excerpt(
                        matcher, record,
                        include_content=bool(my_approvals or (scope != "working" and revision_id == parent.get(c.EFFECTIVE))),
                        candidate=hits.get(name),
                    )
                    if snippet is None:
                        continue
                visible += 1
                if visible <= start:
                    continue
                if len(results) == PAGE_SIZE:
                    return document_page(start + len(results))
                action_revision = revision_id if my_approvals else parent.get(c.WORKING)
                if include_action_revision and action_revision and document_allowed(parent, user, "approve"):
                    action_candidates[parent.name] = action_revision
                results.append(
                    {
                        **revision_view(record),
                        **({"snippet": snippet} if snippet is not None else {}),
                        "company": parent.get(c.COMPANY),
                        "category": parent.category,
                        "mode": parent.get(c.MANAGEMENT_MODE),
                    }
                )
        cursor += len(rows)
    return document_page(None)
