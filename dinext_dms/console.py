"""Personal views and permission-filtered Dinext data for the native console."""

import json
from pathlib import PurePath

import frappe
from document_management import managed
from frappe import _
from frappe.utils import cint

from dinext_dms import catalog
from dinext_dms import constants as c
from dinext_dms.access import approval_session_allowed, document_allowed, require_document, roles
from dinext_dms.identity import fingerprint

TAG = "Document Tag"
VIEW = "Document Saved View"
VIEW_PREFIX = "dinext-"
VIEW_SCHEMA = {"dinext_console": 1}
VIEW_MODES = {"grid", "large", "list"}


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
    if (
        not isinstance(query, str)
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
            "Document Tag Link",
            filters={
                "parent": ("in", list(tags_by_document)),
                "parenttype": c.DOCUMENT,
                "parentfield": "tags",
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
    files = [row.original_file for row in revisions if row.original_file]
    versions = (
        {
            row.name: row
            for row in frappe.get_all(
                "Document Version",
                filters={"name": ("in", sources), "parenttype": c.DOCUMENT, "parentfield": "versions"},
                fields=["name", "parent", "preview_attachment", "preview_status", "ocr_status"],
            )
        }
        if sources
        else {}
    )
    originals = (
        {
            row.name: row
            for row in frappe.get_all(
                "File",
                filters={
                    "name": ("in", files),
                    "attached_to_doctype": "Document Version",
                    "attached_to_field": "attachment",
                },
                fields=["name", "file_name", "attached_to_name"],
            )
        }
        if files
        else {}
    )
    for revision in revisions:
        version = versions.get(revision.source_version_id)
        original = originals.get(revision.original_file)
        if version and version.parent != revision.document:
            version = None
        filename = (
            original.file_name if version and original and original.attached_to_name == version.name else None
        )
        visible[revision.name].update(
            document_date=revision.creation,
            filename=filename,
            preview_ready=bool(
                version and (version.preview_attachment or PurePath(filename or "").suffix.lower() == ".pdf")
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
    selected = _filters(filters)
    settings = options()
    if not _available(selected, settings):
        return {"items": [], "next": None, "unavailable": True}
    result = catalog.list_documents(
        scope=selected["scope"],
        my_approvals=selected["my_approvals"],
        include_action_revision=True,
        query=selected["query"],
        company=selected["company"],
        categories=selected["categories"],
        tags=selected["tags"],
        start=max(0, min(cint(start), 100000)),
    )
    tags = _with_tags((item["document"] for item in result["items"]), settings["tags"])
    for item in result["items"]:
        item["tags"] = tags[item["document"]]
    _add_file_metadata(result["items"])
    return result


def _approval_actions(revision, parent):
    from dinext_common.workflow_approval.api import get_my_source_transitions

    if (
        not revision
        or revision["state"] in c.TERMINAL | {c.DRAFT}
        or not approval_session_allowed()
        or not document_allowed(parent, frappe.session.user, "approve")
    ):
        return []

    name = revision["name"]
    transitions = get_my_source_transitions(c.REVISION, [name]).get(name, [])
    return [
        {
            "label": {
                c.APPROVE_ACTION: _("Approve"),
                c.REJECT_ACTION: _("Reject"),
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
        if transition["next_state"] not in {c.DRAFT, c.REGISTERED, c.WITHDRAWN}
    ]


@frappe.whitelist(methods=["GET"])
def get_document(document: str):
    try:
        result = catalog.detail(document)
    except (frappe.DoesNotExistError, frappe.PermissionError):
        frappe.clear_last_message()
        frappe.throw(_("Document is unavailable."), frappe.DoesNotExistError)
    parent = frappe.get_doc(c.DOCUMENT, result["name"])
    if working := result["working"]:
        working["approval_actions"] = _approval_actions(working, parent)
    result["can_edit_tags"] = document_allowed(parent, frappe.session.user, "edit")
    result["tags"] = _with_tags((parent.name,), _tag_options())[parent.name]
    _add_file_metadata(result["history"])
    return result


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
    assigned = {row.tag for row in parent.tags}
    if assigned.intersection(removals) or additions - assigned:
        for row in list(parent.tags):
            if row.tag in removals:
                parent.remove(row)
        for tag in sorted(additions - assigned):
            parent.append("tags", {"tag": tag})
        with managed.adapter_write():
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
    with managed.adapter_write():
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
    # Other deletion paths remain guarded by the native managed controller.
    frappe.db.delete(VIEW, {"name": row.name, "user": user})
