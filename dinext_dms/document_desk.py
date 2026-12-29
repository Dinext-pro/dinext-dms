"""Revision-scoped projections for the native Document form and Desk list."""

import json
import re

import frappe
from frappe import _, client
from frappe.desk import reportview
from frappe.desk.form import load
from frappe.model import get_permitted_fields
from frappe.permissions import rights
from frappe.utils import cint, evaluate_filters, get_filter

from dinext_dms import authors, console, constants as c, desk_attachments
from dinext_dms.access import (
    REVISION_PRIMARY_FIELDS, catalog_target_reads, document_allowed, is_managed_name, revision_allowed,
    revision_primary_is_visible, roles, visible_primary_context,
)
from dinext_dms.document_fields import can_read_author
from dinext_dms.link_permissions import _fallback
from dinext_dms.revisions import display_state
from dinext_dms.versions import deny_native_version, is_managed_version

# Desk needs these arrays even when a document has no native timeline or attachments.
DOCINFO_LISTS = (
    "attachments", "communications", "automated_messages", "versions", "assignments",
    "shared", "views", "energy_point_logs", "additional_timeline_content", "milestones",
    "comments", "assignment_logs", "attachment_logs", "info_logs", "like_logs", "workflow_logs",
)
COLUMN = re.compile(r"(?:`?tabDocument`?\.)?`?([A-Za-z0-9_]+)`?\Z")
ORDER = re.compile(r"(.+?)(?:\s+(asc|desc))?\Z", re.I)


def _project(parent, revision):
    # The parent's technical fields can refer to a draft the reader cannot see.
    context = visible_primary_context(parent, frappe.session.user) or {}
    return frappe._dict(
        doctype=c.DOCUMENT, name=parent.name, docstatus=0, title=revision.title,
        document_code=revision.document_number, status=display_state(revision),
        current_version=str(revision.revision_number), category=parent.category,
        creation=parent.creation, modified=revision.modified,
        party_type=context.get("doctype"), party_name=context.get("name"),
        expiry_date=parent.expiry_date, review_date=parent.review_date,
        **{c.OWNER_FIELD: c.PROVIDER, c.COMPANY: parent.get(c.COMPANY)},
    )


def _docinfo(name):
    return frappe._dict(
        doctype=c.DOCUMENT, name=name, permissions={key: int(key == "read") for key in rights},
        user_info={}, **{key: [] for key in DOCINFO_LISTS},
    )


def form_document(name):
    detail = console.get_document(name)
    selected = detail["effective"] or detail["working"] or detail["history"][0]
    parent = frappe.get_doc(c.DOCUMENT, name)
    revision = frappe.get_doc(c.REVISION, selected["name"])
    record = _project(parent, revision)
    if can_read_author():
        record[c.REVISION_AUTHOR] = authors.label(authors.profile(revision.owner))
    record["__onload"] = {"dinext_document": detail}
    return record, _docinfo(name)


@frappe.whitelist()
def client_get(doctype: str, name: str | int | None = None, filters=None, parent: str | None = None):
    native = _fallback(client_get, client.get)
    if doctype == c.VERSION:
        if not name and filters is not None:
            matches = client.get_list(doctype, filters=filters, fields=["name"], parent=parent, limit_page_length=1)
            if not matches:
                frappe.throw(_("Document version is unavailable."), frappe.DoesNotExistError)
            name, filters = matches[0].name, None
        if is_managed_version(name):
            deny_native_version()
    if doctype == c.REVISION and not name and filters is not None:
        # Resolve predicates through the native permission query, including the primary-record check.
        matches = frappe.get_list(
            doctype, filters=client.get_safe_filters(filters), pluck="name", limit_page_length=1,
        )
        if not matches:
            frappe.throw(_("You do not have access to this revision."), frappe.DoesNotExistError)
        name, filters = matches[0], None
    return native(doctype=doctype, name=name, filters=filters, parent=parent)


def redact_native_revision_response(request, response):
    """Legacy controller RPCs may serialize raw documents without applying read permlevels."""
    if response.mimetype != "application/json" or response.is_streamed or response.direct_passthrough:
        return
    user = frappe.session.user
    if user == "Administrator":
        return
    raw = response.get_data()
    if c.REVISION.encode() not in raw or not any(f'"{key}"'.encode() in raw for key in REVISION_PRIMARY_FIELDS):
        return

    try:
        payload = json.loads(raw)
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    changed = False
    failure = None
    with catalog_target_reads():
        for key in ("docs", "data", "message"):
            section = payload.get(key)
            records = section if isinstance(section, list) else [section]
            for revision in records:
                if not isinstance(revision, dict) or revision.get("doctype") != c.REVISION:
                    continue
                fields = revision.keys() & REVISION_PRIMARY_FIELDS
                if not fields:
                    continue
                try:
                    if revision_primary_is_visible(revision.get("document"), user):
                        continue
                except Exception as error:
                    failure = error
                for field in fields:
                    del revision[field]
                changed = True
    if changed:
        response.set_data(json.dumps(payload, ensure_ascii=False))
    if failure:
        # Frappe logs after-request errors and sends the response already built.
        raise failure


@frappe.whitelist()
def getdoctype(doctype: str, with_parent: int | bool = False, cached_timestamp: str | None = None):
    native = _fallback(getdoctype, load.getdoctype)
    start = len(frappe.local.message_log)
    result = native(doctype=doctype, with_parent=with_parent, cached_timestamp=cached_timestamp)
    if doctype == c.DOCUMENT and len(frappe.local.message_log) > start:
        # Frappe v15 catches the optional Kanban lookup's PermissionError but
        # leaves its dialog in an otherwise successful metadata response.
        warning = _("User {0} does not have doctype access via role permission for document {1}").format(
            frappe.bold(frappe.session.user), frappe.bold(_("Kanban Board"))
        )
        messages = frappe.local.message_log
        messages[start:] = [entry for entry in messages[start:] if entry.get("message") != warning]
    return result


def _extend_docinfo():
    info = frappe.response.get("docinfo")
    if info and info.get("doctype") and info.get("name"):
        from dinext_dms.file_access import filter_docinfo

        filter_docinfo(info)
        payload = desk_attachments.context(info["doctype"], str(info["name"]), info.get("attachments") or ())
        if payload:
            info["dms_attachments"] = payload


@frappe.whitelist()
def getdoc(doctype: str, name: str | int):
    if doctype == c.VERSION and is_managed_version(name):
        deny_native_version()
    if doctype != c.DOCUMENT or not is_managed_name(name):
        result = _fallback(getdoc, load.getdoc)(doctype=doctype, name=name)
        _extend_docinfo()
        return result
    try:
        record, info = form_document(name)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return []
    frappe.response.docs.append(record)
    frappe.response["docinfo"] = info
    _extend_docinfo()


@frappe.whitelist()
def get_docinfo(doctype: str | None = None, name: str | int | None = None, doc=None):
    supplied = doc
    if isinstance(doc, str) and doc.lstrip().startswith("{"):
        supplied = frappe.parse_json(doc)
    from dinext_dms import scope_access

    if doctype == scope_access.FOLDER_ACCESS or (
        hasattr(supplied, "get") and supplied.get("doctype") == scope_access.FOLDER_ACCESS
    ):
        scope_access.unavailable()
    if hasattr(supplied, "get") and supplied.get("doctype") == c.DOCUMENT:
        doctype, name = c.DOCUMENT, supplied.get("name")
    elif hasattr(supplied, "get") and supplied.get("doctype") == c.VERSION:
        doctype, name = c.VERSION, supplied.get("name")
    if doctype == c.VERSION and is_managed_version(name):
        deny_native_version()
    if doctype == c.DOCUMENT and name and is_managed_name(name):
        _, info = form_document(name)
        frappe.response["docinfo"] = info
        _extend_docinfo()
        return
    result = _fallback(get_docinfo, load.get_docinfo)(doctype=doctype, name=name, doc=doc)
    _extend_docinfo()
    return result


def _fieldname(expression):
    match = COLUMN.fullmatch(expression or "")
    if not match:
        frappe.throw(_("Invalid field name"), frappe.ValidationError)
    return match[1]


def _managed_rows(filters):
    user = frappe.session.user
    if user != "Administrator" and not roles(user).intersection(c.ROLES):
        return
    candidates = {c.OWNER_FIELD: c.PROVIDER, "is_deleted": 0}
    # Typical navigation by ID or category must not scan the catalog.
    for dt, field, operator, value, *_ in filters:
        if dt == c.DOCUMENT and field in {"name", "category"} and operator in {"=", "in", "like"}:
            candidates[field] = (operator, value)
    parents = frappe.get_all(c.DOCUMENT, filters=candidates, fields=[
        "name", "category", "creation", "expiry_date", "review_date", "is_deleted",
        c.OWNER_FIELD, c.COMPANY, c.TARGET_DOCTYPE, c.TARGET_NAME,
        c.TARGET_CREATION, c.EFFECTIVE, c.WORKING,
    ])
    if not parents:
        return
    histories = {}
    for row in frappe.get_all(c.REVISION, filters={"document": ("in", [p.name for p in parents])},
                              fields=["name", "document"], order_by="revision_number desc"):
        histories.setdefault(row.document, []).append(row.name)
    with catalog_target_reads():
        for row in parents:
            parent = frappe.get_doc(c.DOCUMENT, row.name)
            if not document_allowed(parent, user):
                continue
            history = histories.get(parent.name, ())
            for name in dict.fromkeys([parent.get(c.EFFECTIVE), parent.get(c.WORKING), *history]):
                if not name or name not in history:
                    continue
                revision = frappe.get_doc(c.REVISION, name)
                if revision_allowed(revision, user, parent=parent):
                    row = _project(parent, revision)
                    if evaluate_filters(row, filters):
                        yield row
                    break


def list_rows(fields, filters=(), order_by=None, start=0, page_length=100):
    frappe.has_permission(c.DOCUMENT, "read", throw=True)
    fields = list(dict.fromkeys(_fieldname(value) for value in fields))
    order = []
    for part in (order_by or "modified desc").split(","):
        match = ORDER.fullmatch(part.strip())
        if not match:
            frappe.throw(_("Invalid field name"))
        order.append((_fieldname(match[1]), (match[2] or "asc").lower()))
    if not any(name == "name" for name, _ in order):
        order.append(("name", "asc"))
    permitted = set(get_permitted_fields(c.DOCUMENT)) | {"_assign", "_seen", "_liked_by", "_user_tags"}
    fields = [key for key in fields if key in permitted]
    if any(key not in permitted for key, _ in order):
        frappe.throw(_("Invalid field name"))
    raw = [{key: value} for key, value in filters.items()] if isinstance(filters, dict) else filters
    filters = []
    for condition in raw:
        part = get_filter(c.DOCUMENT, condition)
        filters.append([part.doctype, part.fieldname, part.operator, part.value])
    start, size = max(cint(start), 0), max(cint(page_length), 1)
    native_fields = list(dict.fromkeys([*fields, *(key for key, _ in order)]))
    standalone = [*filters, [c.DOCUMENT, c.OWNER_FIELD, "is", "not set"]]
    native = frappe.get_list(c.DOCUMENT, filters=standalone, fields=native_fields,
                             order_by=", ".join(f"{key} {direction}" for key, direction in order),
                             limit_page_length=start + size)
    native_total = len(native)
    if native_total == start + size:
        native_total = frappe.get_list(c.DOCUMENT, filters=standalone, fields=["count(distinct name) as total"],
                                       order_by="")[0].total
    # Linked/child filters belong to the standalone schema. They must never join
    # the managed parent's private child tables.
    managed = list(_managed_rows(filters)) if all(f[0] == c.DOCUMENT for f in filters) else []
    combined = native + managed
    for key, direction in reversed(order):
        def sort_value(row):
            value = row.get(key)
            return (value is not None, value.casefold() if isinstance(value, str) else value)
        combined.sort(key=sort_value, reverse=direction == "desc")
    return [frappe._dict({key: row.get(key) for key in fields}) for row in combined[start:start + size]], native_total + len(managed)


@frappe.whitelist()
def get_list():
    args = reportview.get_form_params()
    if args.doctype != c.DOCUMENT:
        raise frappe.PermissionError
    rows, total = list_rows(args.fields, args.filters or [], args.order_by, args.start, args.page_length)
    return {**(reportview.compress(rows) or {"keys": [], "values": []}), "total": total}
