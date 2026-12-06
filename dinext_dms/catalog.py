"""Permission-filtered document and business record views."""


import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce, Lower

from dinext_dms import acknowledgment, constants as c
from dinext_dms.access import (
    category_allowed,
    can_create_document,
    can_import_attachments,
    can_use_documents,
    catalog_target_reads,
    check_target,
    company_allowed,
    document_allowed,
    read_catalog_record,
    require_document,
    require_primary_record_read,
    require_revision,
    revision_allowed,
    roles,
    visible_primary_context,
)
from dinext_dms.approvals import draft_lifecycle_actions
from dinext_dms.console_models import CatalogOptionsResponse, ManagedDocumentResponse, RevisionCatalogResponse
from dinext_dms.identity import fingerprint
from dinext_dms.link_rules import check_link_target
from dinext_dms.models import RevisionSummary, TargetRecord
from dinext_dms.revisions import can_discard_revision, display_state, was_published
from dinext_dms.target_records import target_creation

SCOPES = {"effective", "working", "archive", "processing_errors", "related"}

PAGE_SIZE = 25
DOCUMENT_ORDERS = {
    "modified_desc": ("modified", "desc"),
    "modified_asc": ("modified", "asc"),
    "creation_desc": ("creation", "desc"),
}
REVISION_ORDERS = {
    "title_asc": ("title", "asc"),
    "title_desc": ("title", "desc"),
    "document_code_asc": ("document_number", "asc"),
}
SORT_OPTIONS = DOCUMENT_ORDERS.keys() | REVISION_ORDERS.keys()


def revision_view(revision) -> RevisionSummary:
    return {
        "name": revision.name,
        "title": revision.title,
        "document": revision.document,
        "number": revision.revision_number,
        "document_number": revision.document_number,
        "state": display_state(revision),
        "workflow_state": revision.workflow_state,
        "publication_status": revision.get("publication_status"),
        "effective_date": revision.get("effective_date"),
        "superseded_by": revision.get("superseded_by"),
        "acknowledgment_state": (
            frappe.db.get_value(acknowledgment.DOCTYPE, {"revision": revision.name}, c.ACK_STATE)
            or revision.get(c.ACK_STATE)
        ),
        "sealed_at": revision.sealed_at,
    }


def readable_revisions(parent, user):
    names = frappe.get_all(c.REVISION, filters={"document": parent.name}, pluck="name", order_by="revision_number desc")
    for name in names:
        item = read_catalog_record(c.REVISION, name)
        if revision_allowed(item, user, parent=parent):
            yield item


def detail(name) -> ManagedDocumentResponse:
    parent = read_catalog_record(c.DOCUMENT, name)
    require_document(parent)
    user = frappe.session.user
    history = []
    working = None
    effective = None
    for item in readable_revisions(parent, user):
        summary = revision_view(item)
        history.append(summary)
        if item.name == parent.get(c.EFFECTIVE):
            effective = summary
            summary.update(acknowledgment.start_options(parent, item))
        if item.name == parent.get(c.WORKING):
            working = summary
            summary.update(draft_lifecycle_actions(parent, item))
            summary["can_discard"] = can_discard_revision(item) and document_allowed(parent, user, "edit")
    if not effective and not working and not history:
        frappe.throw(_("You do not have access to this document."), frappe.PermissionError)

    primary_context = visible_primary_context(parent, user)
    can_edit_references = (bool(primary_context) or not parent.get(c.TARGET_DOCTYPE)) and document_allowed(
        parent, user, "edit",
    )
    return {
        "name": parent.name,
        "primary_context": primary_context,
        "company": parent.get(c.COMPANY),
        "category": parent.category,
        "effective": effective,
        "working": working,
        "history": history,
        "references": _visible_references(parent, user, can_edit_references),
        "can_edit_references": can_edit_references,
        "can_revise": not parent.get(c.WORKING) and document_allowed(parent, user, "edit"),
    }


def _reference_allowed(row, parent, user):
    if not check_target(row.target_doctype, row.target_name, user=user, creation=row.target_creation):
        return False
    return not row.revision or revision_allowed(frappe.get_doc(c.REVISION, row.revision), user, parent=parent)


def _visible_references(parent, user, can_edit):
    rows = frappe.get_all(
        c.REFERENCE,
        filters={"document": parent.name, "relation": ("!=", c.DETACHED_ATTACHMENT)},
        fields=["name", "target_doctype", "target_name", "target_creation", "revision", "relation"],
        order_by="creation asc, name",
    )
    return [
        {
            "id": row.name,
            "doctype": row.target_doctype,
            "name": row.target_name,
            "revision": row.revision,
            "relation": row.relation,
            "can_remove": can_edit and row.relation == "Related",
        }
        for row in rows
        if _reference_allowed(row, parent, user)
    ]


def link(document, target_doctype, target_name, revision=None, relation="Related"):
    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    with require_primary_record_read():
        require_document(parent, "edit")
    target = check_target(target_doctype, target_name, user=frappe.session.user)
    if not target:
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
        if relation == "Evidence" and not was_published(pinned):
            frappe.throw(_("Evidence must refer to a published revision."))
    return insert_reference(document, target, revision, relation, check_rule=True, company=parent.get(c.COMPANY))


def target_identity(target):
    return {"target_doctype": target.doctype, "target_name": target.name, "target_creation": target_creation(target)}


def insert_reference(document, target, revision=None, relation="Related", *, check_rule=False, company=None):
    identity = target_identity(target)
    key = fingerprint([document, target.doctype, target.name, str(identity["target_creation"]), revision, relation])
    if previous := frappe.db.get_value(c.REFERENCE, {"reference_key": key}, "name"):
        return previous
    if check_rule and not check_link_target(
        target.doctype, target.name, user=frappe.session.user, creation=identity["target_creation"], company=company,
    ):
        frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
    return frappe.get_doc({
        "doctype": c.REFERENCE, "document": document, **identity,
        "revision": revision, "relation": relation, "reference_key": key,
    }).insert(ignore_permissions=True).name


def unlink(document, reference):
    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    with require_primary_record_read():
        require_document(parent, "edit")
    row = frappe.db.get_value(
        c.REFERENCE, {"name": reference, "document": parent.name, "relation": "Related"},
        ["name", "target_doctype", "target_name", "target_creation", "revision"], as_dict=True, for_update=True,
    )
    if not row or not _reference_allowed(row, parent, frappe.session.user):
        frappe.throw(_("The reference is unavailable."), frappe.PermissionError)
    frappe.delete_doc(c.REFERENCE, row.name, ignore_permissions=True)


def options() -> CatalogOptionsResponse:
    user = frappe.session.user
    if not can_use_documents(user):
        return {"can_create": False, "can_import_attachments": False, "categories": [], "companies": []}
    user_roles = roles(user)
    categories = []
    for name in frappe.get_all(
        c.CATEGORY, pluck="name", order_by="name"
    ):
        if category_allowed(name, user, user_roles):
            categories.append({"name": name})
    return {
        "can_create": can_create_document(user),
        "can_import_attachments": can_import_attachments(user),
        "categories": categories,
        "companies": [
            name
            for name in frappe.get_all("Company", pluck="name", order_by="name")
            if company_allowed(name, user)
        ],
    }


def target_references(target, *, include_detached=False):
    filters = target_identity(target)
    if not include_detached:
        filters["relation"] = ("!=", c.DETACHED_ATTACHMENT)
    return frappe.get_all(
        c.REFERENCE, filters=filters, fields=["document", "revision", "relation"], order_by="creation asc, name",
    )


def primary_documents(target):
    return frappe.get_all(
        c.DOCUMENT, filters={
            c.OWNER_FIELD: c.PROVIDER, c.TARGET_DOCTYPE: target.doctype, c.TARGET_NAME: target.name,
            c.TARGET_CREATION: target_creation(target),
        }, pluck="name",
    )


def matching_references(doctype, name):
    from frappe.desk.form.load import get_attachments

    from dinext_dms.desk_attachments import file_context_links, native_document_links

    user = frappe.session.user
    target = check_target(doctype, name, user=user)
    if not target:
        frappe.throw(_("You do not have access to this context."), frappe.PermissionError)
    references = {}

    def add(document, revision):
        links = references.setdefault(document, [])
        if revision not in links:
            links.append(revision)

    for row in target_references(target):
        add(row.document, row.revision)
    for document in primary_documents(target):
        add(document, None)
    for document, revision in native_document_links(target, user, include_standalone=False):
        add(document, revision)
    for _file, document, revision in file_context_links(target, get_attachments(doctype, name), user):
        add(document, revision)
    return references


def parse_related_records(filters) -> list[TargetRecord]:
    if "related_records" in filters:
        rows = filters["related_records"]
    else:
        rows = []
        if company := filters.get("company"):
            rows.append({"doctype": "Company", "name": company})
        doctype, name = filters.get("target_doctype"), filters.get("target_name")
        if doctype or name:
            rows.append({"doctype": doctype, "name": name})
    if not isinstance(rows, list):
        frappe.throw(_("Invalid document filters."))

    records = {}
    for row in rows:
        if not isinstance(row, dict):
            frappe.throw(_("Invalid document filters."))
        doctype, name = row.get("doctype"), row.get("name")
        if any(not isinstance(value, str) or not value or len(value) > 140 for value in (doctype, name)):
            frappe.throw(_("Invalid document filters."))
        exact = row.get("exact", False)
        if not isinstance(exact, bool):
            frappe.throw(_("Invalid document filters."))
        records[doctype, name] = {"doctype": doctype, "name": name, **({"exact": True} if exact else {})}
    return list(records.values())


def related_records_allowed(records, user):
    return all(
        company_allowed(row["name"], user) if row["doctype"] == "Company" and not row.get("exact")
        else check_target(row["doctype"], row["name"], user=user) is not None
        for row in records
    )


def _common_references(left, right):
    # A link to the document applies to every revision. Exact links still restrict
    # the result when one of the record types links only to specific revisions.
    if None in left:
        return list(dict.fromkeys(left + right)) if None in right else right
    if None in right:
        return left
    return [revision for revision in left if revision in right]


def related_constraints(records):
    companies = []
    groups = {}
    for row in records:
        doctype, name = row["doctype"], row["name"]
        if doctype == "Company" and not row.get("exact"):
            if not company_allowed(name, frappe.session.user):
                frappe.throw(_("You do not have access to this context."), frappe.PermissionError)
            companies.append(name)
            continue
        group = groups.setdefault(doctype, {})
        for document, revisions in matching_references(doctype, name).items():
            links = group.setdefault(document, [])
            links.extend(revision for revision in revisions if revision not in links)

    references = None
    for group in groups.values():
        if references is None:
            references = group
        else:
            references = {
                document: links
                for document in references.keys() & group.keys()
                if (links := _common_references(references[document], group[document]))
            }
    return companies, references


def personal_revision_transitions(reference_names):
    from dinext_common.workflow_approval.api import MAX_BULK_DOCUMENTS, get_my_source_transitions

    names = list(dict.fromkeys(reference_names))
    transitions = {}
    for start in range(0, len(names), MAX_BULK_DOCUMENTS):
        batch = names[start:start + MAX_BULK_DOCUMENTS]
        transitions.update(get_my_source_transitions(c.REVISION, batch))
        notices = {
            row.name: row.revision for row in frappe.get_all(
                acknowledgment.DOCTYPE, filters={"revision": ("in", batch)}, fields=["name", "revision"],
            )
        }
        if notices:
            for source, actions in get_my_source_transitions(acknowledgment.DOCTYPE, list(notices)).items():
                transitions.setdefault(notices[source], []).extend(actions)
    return transitions


def can_take_sidebar_action(transition, user_roles, *, include_editor_actions=False):
    from dinext_dms.approvals import acknowledgment_actions, acknowledgment_workflow, outcome_workflow

    target = next(iter(transition.get("targets") or ()), {})
    workflow = target.get("workflow") or transition.get("workflow")
    if workflow:
        route = frappe.get_cached_doc("Workflow", workflow)
        if acknowledgment_workflow(route) or acknowledgment.workflow_matches(route):
            if not target.get("name") or not target.get("task_name"):
                return False
            source = read_catalog_record(route.document_type, target["name"])
            return any(
                row.custom_transition_uuid == transition.get("transition_uuid")
                for row in acknowledgment_actions(source, frappe.session.user, task_name=target["task_name"],
                                                   include_start=include_editor_actions)
            )
        if route.workflow_state_field != "workflow_state":
            return False
        if outcome_workflow(route):
            return any(
                row.custom_transition_uuid == transition.get("transition_uuid") and row.allowed in user_roles
                for row in route.transitions
            )
    next_state = transition["next_state"]
    if next_state == c.WITHDRAWN:
        return include_editor_actions and c.EDITOR in user_roles
    return (
        c.APPROVER in user_roles
        and transition["action"] != c.REQUEST_REVIEW
        and next_state not in {c.DRAFT, c.REGISTERED, c.SUBMITTED}
    )


def _personal_approval_revisions(reference_names=None):
    from dinext_common.workflow_approval.api import get_personal_queue

    user_roles = roles(frappe.session.user)
    if reference_names is None:
        revisions = get_personal_queue({"reference_doctype": c.REVISION}, include_transitions=True)
        acknowledgments = get_personal_queue({"reference_doctype": acknowledgment.DOCTYPE}, include_transitions=True)
        notices = _acknowledgment_revisions([task.reference_name for task in acknowledgments])
        tasks = [
            *((task.reference_name, task) for task in revisions),
            *((notices[task.reference_name], task) for task in acknowledgments if task.reference_name in notices),
        ]
        assignments = ((name, [dict(row, workflow=task.workflow) for row in task.available_transitions])
                       for name, task in tasks)
    else:
        assignments = personal_revision_transitions(sorted(reference_names)).items()
    return {
        name for name, actions in assignments
        if any(can_take_sidebar_action(action, user_roles) for action in actions)
    }


def _acknowledgment_revisions(names):
    if not names:
        return {}
    return {
        row.name: row.revision for row in frappe.get_all(
            acknowledgment.DOCTYPE, filters={"name": ("in", names)}, fields=["name", "revision"],
        )
    }


def _matching_approval_revisions(query):
    from dinext_dms.document_fields import can_read_ocr
    from dinext_dms.search import TextQuery, match_revision_batch

    # These names are candidates only. Workflow still checks the assignment,
    # source permission and available transitions before anything enters the list.
    user = frappe.session.user
    tasks = frappe.get_all(
        "Workflow Task", filters={"reference_doctype": ("in", (c.REVISION, acknowledgment.DOCTYPE)),
                                  "approver": user, "status": "Working", "round_status": "Open"},
        fields=["reference_doctype", "reference_name"],
    )
    notices = _acknowledgment_revisions([
        task.reference_name for task in tasks if task.reference_doctype == acknowledgment.DOCTYPE
    ])
    assignments = [
        task.reference_name if task.reference_doctype == c.REVISION else notices.get(task.reference_name)
        for task in tasks
    ]
    task_revisions = {name for name in assignments if name}
    if not task_revisions:
        return set()
    revisions = frappe.get_all(c.REVISION, filters={"name": ("in", sorted(task_revisions))},
                                fields=["name", "document"])
    if revisions:
        matcher = TextQuery(query)
        include_content = can_read_ocr(user)
        matches = set()
        for start in range(0, len(revisions), 100):
            matches.update(match_revision_batch(
                [row.name for row in revisions[start:start + 100]], matcher,
                include_content=include_content, candidates={},
            ))
        # Keep all assigned revisions of matching documents for the usual
        # latest-assignment selection and final live text validation.
        documents = {row.document for row in revisions if row.name in matches}
        revisions = [row for row in revisions if row.document in documents]
    names = {row.name for row in revisions}
    if sum(name in names for name in assignments) > len(names):
        # The scoped API resolves single-task sources. Concurrent processes
        # still use the queue's individual task transitions.
        return None
    return names


def add_page_actions(items, parents):
    """Read assignments for the visible documents, including older revisions still awaiting acknowledgment."""
    if not items:
        return
    user = frappe.session.user
    task = frappe.qb.DocType("Workflow Task")
    revision = frappe.qb.DocType(c.REVISION)
    notice = frappe.qb.DocType(acknowledgment.DOCTYPE)
    assigned = (task.approver == user) & (task.status == "Working") & (task.round_status == "Open")
    open_revision_tasks = frappe.qb.from_(task).select(task.reference_name).where(
        (task.reference_doctype == c.REVISION) & assigned
    )
    open_acknowledgment_revisions = (
        frappe.qb.from_(notice).join(task).on(task.reference_name == notice.name).select(notice.revision)
        .where((task.reference_doctype == acknowledgment.DOCTYPE) & assigned)
    )
    candidates = (
        frappe.qb.from_(revision).select(revision.name, revision.document, revision.revision_number)
        .where(revision.document.isin(list(parents)))
        .where(revision.name.isin(open_revision_tasks) | revision.name.isin(open_acknowledgment_revisions))
        .orderby(revision.revision_number, order=frappe.qb.desc).orderby(revision.name).run(as_dict=True)
    )
    assigned = _personal_approval_revisions({row.name for row in candidates})
    by_document = {}
    for row in candidates:
        if row.name not in assigned:
            continue
        revision = frappe.get_doc(c.REVISION, row.name)
        if revision_allowed(revision, user, parent=parents[row.document]):
            by_document.setdefault(row.document, []).append(row)
    for item in items:
        if matches := by_document.get(item["document"]):
            item.update(action_revision=matches[0].name, action_revisions=matches)


def _ordered_candidates(filters, sort_by, revision_field, start, references, pending, *,
                        simple_selection, include_working, selected_tags, physical_folders=None, previews_only=False):
    document = frappe.qb.DocType(c.DOCUMENT)
    candidates = frappe.qb.get_query(c.DOCUMENT, fields=["name"], filters=filters)
    candidates = candidates.where(Coalesce(document.is_deleted, 0) == 0).limit(100).offset(start)
    if selected_tags:
        link = frappe.qb.DocType(c.TAG_LINK)
        tagged = (
            frappe.qb.from_(link).select(link.parent)
            .where((link.parenttype == c.DOCUMENT) & (link.parentfield == c.TAGS_FIELD))
            .where(link.tag.isin(sorted(selected_tags)))
        )
        candidates = candidates.where(document.name.isin(tagged))

    if sort_by in DOCUMENT_ORDERS:
        field, direction = DOCUMENT_ORDERS[sort_by]
        order = frappe.qb.asc if direction == "asc" else frappe.qb.desc
        candidates = candidates.orderby(document[field], document.name, order=order)
        if not simple_selection and physical_folders is None and not previews_only:
            return [(name, None) for (name,) in candidates.run()]

    revision = frappe.qb.DocType(c.REVISION)
    # The join enumerates only revisions that could be displayed. The caller still
    # checks the actual link, personal queue selection and permission before paging.
    default_revision = revision.name == document[revision_field]
    if include_working:
        missing_effective = document[c.EFFECTIVE].isnull() | (document[c.EFFECTIVE] == "")
        default_revision |= missing_effective & (revision.name == document[c.WORKING])
    chosen = default_revision
    if pending is not None:
        chosen = revision.name.isin(sorted(pending))
    elif references is not None:
        pinned = {name for links in references.values() for name in links if name}
        if pinned:
            unpinned = [name for name, links in references.items() if None in links]
            chosen = revision.name.isin(sorted(pinned))
            if unpinned:
                chosen |= default_revision & document.name.isin(unpinned)
    candidates = candidates.select(revision.name).join(revision).on(revision.document == document.name).where(chosen)
    if physical_folders is not None:
        names = [name for name in physical_folders if name]
        condition = revision.folder.isin(names) if names else None
        if "" in physical_folders:
            at_root = revision.folder.isnull() | (revision.folder == "")
            condition = at_root if condition is None else condition | at_root
        if condition is None:
            return []
        candidates = candidates.where(condition)
    if previews_only:
        version = frappe.qb.DocType(c.VERSION)
        candidates = candidates.join(version).on(
            (version.name == revision.source_version_id) & (version.document == revision.document)
            & (version.original_id == revision.original_file)
        ).where((Coalesce(version.preview_checksum, "") != "") | Lower(version.file_name).like("%.pdf"))
    if sort_by in DOCUMENT_ORDERS and not simple_selection:
        candidates = candidates.orderby(revision.name)
    if sort_by in REVISION_ORDERS:
        field, direction = REVISION_ORDERS[sort_by]
        candidates = (
            candidates.orderby(revision[field], order=frappe.qb.asc if direction == "asc" else frappe.qb.desc)
            .orderby(document.name, revision.name, order=frappe.qb.asc)
        )
    return candidates.run()


def split_identifier_query(query):
    explicit = query[:3].casefold() == "id:"
    return explicit, query[3:].strip() if explicit else query


def identifier_record(doctype, query):
    name = frappe.db.get_value(doctype, query, "name") if query else None
    if name and name.casefold() == query.casefold():
        try:
            return read_catalog_record(doctype, name)
        except frappe.DoesNotExistError:
            frappe.clear_last_message()
    return None


def readable_document_identifier(query, user):
    if document := identifier_record(c.DOCUMENT, query):
        if document_allowed(document, user) and next(readable_revisions(document, user), None):
            return document.name
    return None


def matches_tags(document, selected_tags):
    return not selected_tags or any(row.tag in selected_tags for row in document.get(c.TAGS_FIELD) or ())


@catalog_target_reads()
def list_documents(
    *,
    scope="effective",
    processing_errors=False,
    my_approvals=False,
    include_action_revision=False,
    query="",
    company=None,
    category=None,
    target_doctype=None,
    target_name=None,
    related_records=(),
    start=0,
    sort_by="modified_desc",
    categories=(),
    tags=(),
    exact_revision=None,
    exact_document=None,
    page_size=None,
    scan_start=None,
    physical_folders=None,
    with_folder=False,
    previews_only=False,
) -> RevisionCatalogResponse:
    page_size = page_size or PAGE_SIZE
    if scope not in SCOPES or sort_by not in SORT_OPTIONS:
        frappe.throw(_("Unknown document filter."))
    if bool(target_doctype) != bool(target_name) or (scope == "related" and not (target_doctype or related_records)):
        frappe.throw(_("Select a complete business context."))
    user = frappe.session.user
    if user != "Administrator" and not roles(user).intersection(c.ROLES):
        return {"items": [], "next": None}

    companies, references = related_constraints(related_records)
    if target_doctype:
        references = matching_references(target_doctype, target_name)
    if exact_revision:
        if references is not None:
            linked = references.get(exact_revision.document, ())
            if None not in linked and exact_revision.name not in linked:
                return {"items": [], "next": None}
        references = {exact_revision.document: [exact_revision.name]}
    filters = {c.OWNER_FIELD: c.PROVIDER}
    if company:
        filters[c.COMPANY] = company
    elif companies:
        filters[c.COMPANY] = ("in", companies)
    if category:
        filters["category"] = category
    elif categories:
        filters["category"] = ("in", categories)
    document_names = references.keys() if references is not None else None
    if document_names is not None and not document_names:
        return {"items": [], "next": None}
    needle = "" if exact_revision else str(query or "").strip()[:180]
    if exact_document is None and needle:
        explicit, text = split_identifier_query(needle)
        exact_document = readable_document_identifier(text, user)
        if explicit and not exact_document:
            return {"items": [], "next": None}
    if exact_document:
        needle = ""
        if document_names is not None and exact_document not in document_names:
            return {"items": [], "next": None}
    pending = None
    assigned_by_document = {}
    if my_approvals:
        scope_names = None
        if exact_revision:
            scope_names = {exact_revision.name}
        elif exact_document:
            scope_names = set(frappe.get_all(c.REVISION, filters={"document": exact_document}, pluck="name"))
        elif needle:
            scope_names = _matching_approval_revisions(needle)
        pending = _personal_approval_revisions(scope_names)
        if pending:
            for row in frappe.get_all(
                c.REVISION, filters={"name": ("in", sorted(pending))},
                fields=["name", "document", "revision_number"], order_by="revision_number desc, name",
            ):
                assigned_by_document.setdefault(row.document, []).append(row)
        assigned_names = assigned_by_document.keys()
        document_names = assigned_names if document_names is None else document_names & assigned_names
        if not document_names:
            return {"items": [], "next": None}

    if exact_document:
        if document_names is not None and exact_document not in document_names:
            return {"items": [], "next": None}
        filters["name"] = exact_document
    elif document_names is not None:
        filters["name"] = ("in", sorted(document_names))

    revision_field = c.WORKING if my_approvals or scope == "working" else c.EFFECTIVE
    include_working = scope == "related" and not my_approvals
    simple_selection = references is None and pending is None and not include_working
    cursor = (scan_start or 0) if simple_selection else 0
    visible = start if cursor else 0
    results = []

    page_parents = {}

    def document_page(next_start, next_scan=None):
        if include_action_revision and not my_approvals:
            add_page_actions(results, page_parents)
        result = {"items": results, "next": next_start}
        if scan_start is not None and simple_selection and next_scan is not None:
            result["next_scan"] = next_scan
        return result

    selected_tags = set(tags)
    hits = {}
    if needle:
        from dinext_dms.document_fields import can_read_ocr
        from dinext_dms.search import TextQuery, candidate_revisions, match_revision_batch, revision_search_excerpt

        matcher = TextQuery(needle)
        ocr_allowed = can_read_ocr(user)
        if scope != "working" and not my_approvals:
            hits = {row["document"]: row for row in candidate_revisions(needle, with_snapshot=True)}
    while rows := _ordered_candidates(
        filters, sort_by, revision_field, cursor, references, pending, simple_selection=simple_selection,
        include_working=include_working, selected_tags=selected_tags,
        physical_folders=physical_folders, previews_only=previews_only,
    ):
        matching_revisions = None
        if needle and simple_selection:
            # Candidate matches are internal. Permissions and the exact live excerpt still
            # have to be checked before any document or text can enter the result.
            matching_revisions = match_revision_batch(
                [revision for _, revision in rows], matcher, include_content=ocr_allowed and scope != "working",
                candidates=hits,
            )
        for index, (name, ordered_revision) in enumerate(rows):
            if matching_revisions is not None and ordered_revision not in matching_revisions:
                continue
            parent = read_catalog_record(c.DOCUMENT, name)
            if not document_allowed(parent, user):
                continue
            if not matches_tags(parent, selected_tags):
                continue
            assigned = [
                row for row in assigned_by_document.get(name, ())
                if revision_allowed(read_catalog_record(c.REVISION, row.name), user, parent=parent)
            ]
            selected = parent.get(revision_field)
            if include_working and not selected:
                selected = parent.get(c.WORKING)
            if my_approvals:
                selected = assigned[0].name if assigned else None
            options_ = references[name] if references is not None else [None]
            for revision_id in dict.fromkeys(pinned or selected for pinned in options_):
                if not revision_id or (ordered_revision and ordered_revision != revision_id):
                    continue
                if scope == "working" and revision_id != parent.get(c.WORKING):
                    continue
                if my_approvals and revision_id not in {row.name for row in assigned}:
                    continue
                record = read_catalog_record(c.REVISION, revision_id)
                if record.document != parent.name or not revision_allowed(record, user, parent=parent):
                    continue
                if processing_errors or scope == "processing_errors":
                    status = frappe.db.get_value(
                        c.VERSION,
                        {"name": record.source_version_id, "document": name, "original_id": record.original_file},
                        ["ocr_status", "preview_status"],
                    )
                    if not status or "Failed" not in status:
                        continue
                snippet = None
                if needle:
                    snippet = revision_search_excerpt(
                        matcher, record,
                        include_content=ocr_allowed and bool(
                            my_approvals or (scope != "working" and revision_id == parent.get(c.EFFECTIVE))
                        ),
                        candidate=hits.get(name),
                    )
                    if snippet is None:
                        continue
                visible += 1
                if visible <= start:
                    continue
                if len(results) == page_size:
                    return document_page(start + len(results), cursor + index)
                page_parents[name] = parent
                results.append(
                    {
                        **revision_view(record),
                        **({"physical_folder": record.folder} if with_folder else {}),
                        **(
                            {"action_revision": assigned[0].name, "action_revisions": assigned}
                            if include_action_revision and assigned else {}
                        ),
                        **({"snippet": snippet} if snippet is not None else {}),
                        "company": parent.get(c.COMPANY),
                        "category": parent.category,
                    }
                )
        cursor += len(rows)
    return document_page(None)
