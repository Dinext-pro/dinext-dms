"""Personal views and permission-filtered Dinext data for the native console."""

import json
import re
from pathlib import PurePath

import frappe
from document_management.frappe_document_management.utils.document_provider import provider_write
from frappe import _
from frappe.utils import cint

from dinext_dms import catalog
from dinext_dms import constants as c
from dinext_dms.access import document_allowed, require_document, require_revision, revision_allowed, roles
from dinext_dms.identity import fingerprint

TAG = "Document Tag"
VIEW = "Document Saved View"
VIEW_PREFIX = "dinext-"
VIEW_SCHEMA = {"dinext_console": 1}
VIEW_MODES = {"grid", "large", "list"}
REVISION_ID = re.compile(r"[0-9a-v]{10}", re.ASCII | re.IGNORECASE)


def _can_use_console():
    user = frappe.session.user
    return user == "Administrator" or bool(roles(user).intersection(c.ROLES))


def _tag_options():
    if not frappe.has_permission(TAG, "read"):
        return []
    return frappe.get_list(TAG, fields=["name", "color", "is_active"], order_by="name", limit_page_length=0)


def _json(value, default, expected_type):
    if value is None:
        return default
    try:
        parsed = frappe.parse_json(value)
    except (TypeError, ValueError):
        parsed = None
    if not isinstance(parsed, expected_type):
        frappe.throw(_("Invalid document filters."))
    return parsed


def _names(value):
    names = _json(value, [], list)
    if any(not isinstance(name, str) or not name or len(name) > 140 for name in names):
        frappe.throw(_("Invalid document filters."))
    return list(dict.fromkeys(names))


def _filters(value):
    filters = _json(value, {}, dict)
    query = filters.get("query", "")
    company = filters.get("company") or None
    scope = filters.get("scope") or "effective"
    my_approvals = filters.get("my_approvals", False)
    view_mode = filters.get("view_mode") or "grid"
    sort_by = filters.get("sort_by") or "modified_desc"
    if (
        not isinstance(sort_by, str)
        or sort_by not in catalog.SORT_OPTIONS
        or not isinstance(query, str)
        or (company is not None and (not isinstance(company, str) or len(company) > 140))
        or not isinstance(scope, str)
        or scope not in catalog.SCOPES
        or not isinstance(my_approvals, bool)
        or not isinstance(view_mode, str)
        or view_mode not in VIEW_MODES
    ):
        frappe.throw(_("Invalid document filters."))
    return {
        "query": query.strip()[:180],
        "company": company,
        "scope": scope,
        "my_approvals": my_approvals,
        "view_mode": view_mode,
        "sort_by": sort_by,
        "categories": _names(filters.get("categories")),
        "tags": _names(filters.get("tags")),
    }


def _available(filters, settings):
    return (
        (not filters["company"] or filters["company"] in settings["companies"])
        and set(filters["categories"]).issubset(row["name"] for row in settings["categories"])
        and set(filters["tags"]).issubset(row["name"] for row in settings["tags"])
    )


def _with_tags(names, options):
    tags_by_document = {name: [] for name in names}
    visible_tags = {tag.name: tag for tag in options}
    if tags_by_document and visible_tags:
        for row in frappe.get_all(
            c.TAG_LINK,
            filters={
                "parent": ("in", list(tags_by_document)),
                "parenttype": c.DOCUMENT,
                "parentfield": c.TAGS_FIELD,
                "tag": ("in", list(visible_tags)),
            },
            fields=["parent", "tag"],
            order_by="idx",
        ):
            if visible := visible_tags.get(row.tag):
                tags_by_document[row.parent].append(visible)
    return tags_by_document


def _add_file_metadata(rows):
    visible = {row["name"]: row for row in rows}
    if not visible:
        return
    revisions = frappe.get_all(
        c.REVISION,
        filters={"name": ("in", list(visible))},
        fields=["name", "document", "source_version_id", "original_file", "creation"],
    )
    sources = [row.source_version_id for row in revisions if row.source_version_id]
    versions = {
        row.name: row
        for row in frappe.get_all(
            c.VERSION,
            filters={"name": ("in", sources)},
            fields=["name", "document", "file_name", "original_id", "preview_checksum", "preview_status", "ocr_status"],
        )
    } if sources else {}
    for revision in revisions:
        version = versions.get(revision.source_version_id)
        if version and (version.document != revision.document or version.original_id != revision.original_file):
            version = None
        filename = version.file_name if version else None
        visible[revision.name].update(
            document_date=revision.creation,
            filename=filename,
            preview_ready=bool(
                version and (version.preview_checksum or PurePath(filename or "").suffix.lower() == ".pdf")
            ),
            preview_status=version.preview_status if version else None,
            ocr_status=version.ocr_status if version else None,
        )


@frappe.whitelist(methods=["GET"])
def options():
    can_use = _can_use_console()
    return {
        **catalog.options(),
        "tags": _tag_options() if can_use else [],
        "can_save_view": can_use,
    }


@frappe.whitelist(methods=["GET"])
def list_documents(filters=None, start=0):
    return _search_page(filters, start=start)


@frappe.whitelist(methods=["GET"])
def semantic_documents(filters=None):
    return _search_page(filters, semantic=True)


def _search_page(filters, *, start=0, semantic=False):
    selected = _filters(filters)
    settings = options()
    if not _available(selected, settings):
        return {"items": [], "next": None, "unavailable": True}
    if semantic and (selected["scope"] != "effective" or selected["my_approvals"]):
        frappe.throw(_("Semantic search is available for effective documents."))

    query = selected["query"]
    revision = None
    if REVISION_ID.fullmatch(query):
        name = frappe.db.get_value(c.REVISION, query.lower(), "name")
        if name:
            candidate = frappe.get_doc(c.REVISION, name)
            if revision_allowed(candidate, frappe.session.user):
                revision = candidate
        # An unknown or unreadable opaque key can also be a registration number.
        # Keep the same local text fallback for both. Ordinary words still use semantic search.
        if any(char.isdigit() for char in query):
            semantic = False
    if semantic and not revision and not catalog.DOCUMENT_ID.fullmatch(query):
        return _semantic_page(selected, settings["tags"])
    return _catalog_page(selected, settings["tags"], start, revision)


def _catalog_page(selected, tag_options, start, revision):
    result = catalog.list_documents(
        scope=selected["scope"],
        my_approvals=selected["my_approvals"],
        include_action_revision=True,
        sort_by=selected["sort_by"],
        query=selected["query"],
        exact_revision=revision,
        company=selected["company"],
        categories=selected["categories"],
        tags=selected["tags"],
        start=max(0, min(cint(start), 100000)),
    )
    tags = _with_tags((item["document"] for item in result["items"]), tag_options)
    for item in result["items"]:
        item["tags"] = tags[item["document"]]
    _add_file_metadata(result["items"])
    return result


def _workflow_actions(transitions, user_roles):
    return [
        {
            "action": transition["action"],
            "next_state": transition["next_state"],
            "label": {
                c.APPROVE_ACTION: _("Approve"),
                c.REJECT_ACTION: _("Reject", context="DMS revision"),
            }.get(transition["action"]) or _(transition["action"]),
            "decision": {
                c.APPROVED: "approve",
                c.REJECTED: "reject",
            }.get(transition["next_state"]),
            "task_name": transition["targets"][0]["task_name"],
            "transition_uuid": transition["transition_uuid"],
            "comment_is_required": transition["comment_is_required"],
        }
        for transition in transitions
        if catalog.can_take_sidebar_action(transition, user_roles, include_start=True)
    ]


def _semantic_page(selected, tag_options):
    from dinext_dms.semantic import search

    hits = search(selected["query"], filters=selected, limit=25)
    if hits.get("status") == "unconfigured":
        return {"items": [], "next": None, "notice": _("Configure Yandex Cloud AI Studio for document search and chat.")}

    user = frappe.session.user
    items = []
    parents = {}
    for hit in hits["results"]:
        parent = frappe.get_doc(c.DOCUMENT, hit["document"])
        if parent.get(c.EFFECTIVE) != hit["revision"] or not document_allowed(parent, user):
            continue
        record = frappe.get_doc(c.REVISION, hit["revision"])
        if not revision_allowed(record, user, parent=parent):
            continue
        parents[parent.name] = parent
        items.append({
            **catalog.revision_view(record),
            "company": parent.get(c.COMPANY),
            "category": parent.category,
            "mode": parent.get(c.MANAGEMENT_MODE),
        })

    catalog.add_page_actions(items, parents)
    tags = _with_tags(parents, tag_options)
    for item in items:
        item["tags"] = tags[item["document"]]
    _add_file_metadata(items)
    return {"items": items, "next": None}


@frappe.whitelist(methods=["GET"])
def get_document(document: str):
    try:
        result = catalog.detail(document)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        frappe.clear_last_message()
        frappe.throw(_("Document is unavailable."), frappe.DoesNotExistError)
    parent = frappe.get_doc(c.DOCUMENT, result["name"])
    transitions = catalog.personal_revision_transitions(row["name"] for row in result["history"])
    user_roles = roles(frappe.session.user)
    for revision in result["history"]:
        actions = _workflow_actions(transitions.get(revision["name"], []), user_roles)
        if actions or revision is result["working"]:
            revision["approval_actions"] = actions
    from dinext_dms.sharing import can_share

    result["can_share"] = bool(result["effective"] and can_share(parent, result["effective"]["name"]))
    result["expiry_date"] = parent.get("expiry_date")
    result["review_date"] = parent.get("review_date")
    result["can_edit_tags"] = document_allowed(parent, frappe.session.user, "edit")
    result["tags"] = _with_tags((parent.name,), _tag_options())[parent.name]
    _add_file_metadata(result["history"])
    return result


@frappe.whitelist(methods=["POST"])
def quick_edit(document: str, revision: str, title=None, document_number=None,
               expiry_date=None, review_date=None, operation_id=None):
    from dinext_dms.ingestion import ingest
    from dinext_dms.lifecycle import set_document_dates
    from dinext_dms.revisions import read_original

    # Ingestion serializes retries by user first, then locks the logical document.
    if title is not None or document_number is not None:
        frappe.db.get_value("User", frappe.session.user, "name", for_update=True)
    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    require_document(parent, "edit")
    source = frappe.get_doc(c.REVISION, revision)
    if source.document != parent.name:
        frappe.throw(_("The revision does not belong to this document."), frappe.PermissionError)
    require_revision(source, parent=parent)
    new_title = source.title if title is None else title
    new_number = (source.document_number or "") if document_number is None else document_number
    if (new_title, new_number) != (source.title, source.document_number or ""):
        if parent.get(c.EFFECTIVE) != source.name:
            frappe.throw(_("Select the effective revision to change its title or number."))
        filename, content = read_original(source)
        revision = ingest(
            document=parent.name, title=new_title, document_number=new_number,
            filename=filename, content=content, operation_id=operation_id,
        ).name
    if expiry_date is not None or review_date is not None:
        set_document_dates(
            parent.name,
            parent.get("expiry_date") if expiry_date is None else expiry_date,
            parent.get("review_date") if review_date is None else review_date,
        )
    return {"document": parent.name, "revision": revision}


@frappe.whitelist(methods=["POST"])
def update_tags(document: str, add=None, remove=None):
    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    require_document(parent, "edit")
    allowed = {tag.name: tag for tag in _tag_options()}
    additions, removals = set(_names(add)), set(_names(remove))
    if (
        additions.intersection(removals)
        or not removals.issubset(allowed)
        or any(not allowed.get(name) or not allowed[name].is_active for name in additions)
    ):
        frappe.throw(_("One or more tags are unavailable."))
    assigned = {row.tag for row in parent.get(c.TAGS_FIELD)}
    if assigned.intersection(removals) or additions - assigned:
        for row in list(parent.get(c.TAGS_FIELD)):
            if row.tag in removals:
                parent.remove(row)
        for tag in sorted(additions - assigned):
            parent.append(c.TAGS_FIELD, {"tag": tag})
        with provider_write(c.PROVIDER):
            parent.save(ignore_permissions=True)
    return _with_tags((parent.name,), list(allowed.values()))[parent.name]


def _require_view_access():
    if not _can_use_console():
        frappe.throw(_("You do not have access to document views."), frappe.PermissionError)
    return frappe.session.user


def _stored_filters(value):
    try:
        stored = json.loads(value or "{}")
    except (TypeError, ValueError):
        return None
    if isinstance(stored, dict) and stored.get("dinext_console") == VIEW_SCHEMA["dinext_console"]:
        return stored
    return None


@frappe.whitelist(methods=["GET"])
def list_saved_views():
    if not _can_use_console():
        return []
    settings = options()
    saved = []
    for row in frappe.get_all(
        VIEW,
        filters={"user": frappe.session.user, "name": ("like", VIEW_PREFIX + "%")},
        fields=["name", "view_name", "filters_json"],
        order_by="view_name, name",
    ):
        if stored := _stored_filters(row.filters_json):
            filters = _filters(stored)
            saved.append(
                {
                    "name": row.name,
                    "view_name": row.view_name,
                    "filters": filters if _available(filters, settings) else None,
                }
            )
    return saved


@frappe.whitelist(methods=["POST"])
def save_saved_view(view_name: str, filters):
    user = _require_view_access()
    title = (view_name or "").strip()
    if not title or len(title) > 140:
        frappe.throw(_("Enter a valid view name."))
    values = _filters(filters)
    if not _available(values, options()):
        frappe.throw(_("One or more saved filters are unavailable."))

    name = VIEW_PREFIX + fingerprint([user, title.casefold()])
    # Serialize saves of the same user's views, including the first save of a name.
    frappe.db.get_value("User", user, "name", for_update=True)
    previous = frappe.db.get_value(
        VIEW, name, ["name", "user", "filters_json"], as_dict=True, for_update=True
    )
    if previous and (previous.user != user or not _stored_filters(previous.filters_json)):
        frappe.throw(_("Saved view is unavailable."), frappe.DoesNotExistError)
    doc = frappe.get_doc(VIEW, name, for_update=True) if previous else frappe.new_doc(VIEW)
    doc.user = user
    doc.view_name = title
    doc.filters_json = json.dumps({**VIEW_SCHEMA, **values}, ensure_ascii=False)
    if previous:
        doc.save(ignore_permissions=True)
    else:
        doc.insert(ignore_permissions=True, set_name=name)
    return {"name": doc.name, "view_name": title, "filters": values}


@frappe.whitelist(methods=["POST"])
def delete_saved_view(view: str):
    user = _require_view_access()
    row = frappe.db.get_value(
        VIEW, {"name": view, "user": user}, ["name", "filters_json"], as_dict=True, for_update=True
    )
    if not row or not row.name.startswith(VIEW_PREFIX) or not _stored_filters(row.filters_json):
        frappe.throw(_("Saved view is unavailable."), frappe.DoesNotExistError)
    frappe.db.delete(VIEW, {"name": row.name, "user": user})
