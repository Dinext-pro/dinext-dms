"""Explicit transfer of the development site's catalog records; never called by migrate."""

import frappe
from frappe.model.dynamic_links import get_dynamic_links, invalidate_distinct_link_doctypes

from dinext_dms import constants as c
from dinext_dms.legacy_storage import _INTERMEDIATE_VERSION
from dinext_dms.storage import read_blob

_FIELDS = (
    "name", "title", "category", "status", "is_deleted", "owner", "creation", "modified",
    "modified_by", "docstatus", c.COMPANY, c.MANAGEMENT_MODE, c.TARGET_DOCTYPE, c.TARGET_NAME,
    c.TARGET_CREATION, c.EFFECTIVE, c.WORKING,
)
_REVISION_FIELDS = (
    "name", "document", "source_version_id", "original_file", "original_sha256", "docstatus",
    "workflow_state", "content_fingerprint",
)


def _catalog():
    rows = frappe.get_all(c.LEGACY_DOCUMENT, fields=list(_FIELDS), order_by="name")
    for row in rows:
        if row.get(c.MANAGEMENT_MODE) not in c.MODES:
            raise frappe.ValidationError(f"Unrecognized mode for {row.name}.")
        existing = frappe.db.get_value(c.DOCUMENT, row.name, [*_FIELDS, c.OWNER_FIELD], as_dict=True)
        if existing and (
            existing.get(c.OWNER_FIELD) != c.PROVIDER
            or any(existing[field] != row[field] for field in _FIELDS)
        ):
            raise frappe.ValidationError(f"Conflicting Document record: {row.name}.")
    return rows


def _verify_content(documents):
    revisions = frappe.get_all(
        c.REVISION, filters={"document": ("in", list(documents))}, fields=list(_REVISION_FIELDS), order_by="name",
    )
    versions = frappe.get_all(
        _INTERMEDIATE_VERSION,
        filters={"document": ("in", list(documents))},
        fields=["name", "document", "original_id", "file_checksum", "file_size", "preview_checksum"],
        order_by="name",
    )
    identities = {row.name: row.document for row in revisions}
    version_rows = {row.name: row for row in versions}
    for document in documents.values():
        for field in (c.EFFECTIVE, c.WORKING):
            pointer = document.get(field)
            if pointer and identities.get(pointer) != document.name:
                raise frappe.ValidationError(f"Broken revision pointer on {document.name}.")
    for revision in revisions:
        version = version_rows.get(revision.source_version_id)
        if (
            not version or version.document != revision.document
            or version.original_id != revision.original_file or version.file_checksum != revision.original_sha256
        ):
            raise frappe.ValidationError(f"File identity differs for {revision.name}.")
    for version in versions:
        if len(read_blob(version.name, "original", version.file_checksum, expected_size=version.file_size)) != version.file_size:
            raise frappe.ValidationError(f"File size differs for {version.name}.")
        if version.preview_checksum:
            read_blob(version.name, "preview", version.preview_checksum)
    return revisions, versions


def _dynamic_references(names):
    seen = set()
    for field in get_dynamic_links():
        key = (field.parent, field.options, field.fieldname)
        if key in seen or not frappe.db.has_table(field.parent):
            continue
        if not frappe.db.has_column(field.parent, field.options):
            continue
        seen.add(key)
        if not frappe.db.has_column(field.parent, field.fieldname):
            continue
        filters = {field.options: c.LEGACY_DOCUMENT, field.fieldname: ("in", names)}
        for name in frappe.get_all(field.parent, filters=filters, pluck="name"):
            yield field.parent, name, field.options


def _open_tasks(revisions):
    return frappe.get_all(
        "Workflow Task",
        filters={"reference_doctype": c.REVISION, "reference_name": ("in", [row.name for row in revisions]),
                 "status": "Working"},
        pluck="name", order_by="name",
    )


def transfer(phase="plan"):
    """Run on localhost using bench execute and phase plan, copy or verify."""
    frappe.only_for("System Manager")
    if phase not in ("plan", "copy", "verify"):
        raise frappe.ValidationError("Choose plan, copy or verify.")
    if phase == "copy" and not frappe.conf.maintenance_mode:
        raise frappe.ValidationError("Enable maintenance mode and pause workers before copying records.")

    report = {"phase": phase, "documents": 0, "revisions": 0, "versions": 0, "open_tasks": 0, "tags": 0}
    if not frappe.db.has_table(c.LEGACY_DOCUMENT):
        return report
    if not frappe.db.has_column(c.DOCUMENT, c.OWNER_FIELD):
        raise frappe.ValidationError("Apply the target Document schema before transferring records.")

    if phase == "copy":
        frappe.db.get_value("DocType", c.LEGACY_DOCUMENT, "name", for_update=True)
    try:
        documents = {row.name: row for row in _catalog()}
        if not documents:
            return report
        names = sorted(documents)
        revisions, versions = _verify_content(documents)
        active_tasks = _open_tasks(revisions)
        dynamic_links = list(_dynamic_references(names))
        if frappe.db.exists(c.REFERENCE, {"document": ("in", names), "revision": ("is", "set")}):
            for link in frappe.get_all(
                c.REFERENCE, filters={"document": ("in", names), "revision": ("is", "set")},
                fields=["name", "document", "revision"],
            ):
                if frappe.db.get_value(c.REVISION, link.revision, "document") != link.document:
                    raise frappe.ValidationError(f"Broken reference: {link.name}.")
        shares = {"share_doctype": ("in", [c.LEGACY_DOCUMENT, c.DOCUMENT]), "share_name": ("in", names)}
        if frappe.db.exists("DocShare", shares):
            raise frappe.ValidationError("Remove legacy document shares before copying records.")

        for derived in ("Document Share Link", "Document Page", "Document Chunk"):
            if frappe.db.exists(derived, {"document": ("in", names)}):
                raise frappe.ValidationError(f"Resolve old autonomous {derived} rows before transferring.")

        tags = frappe.get_all(
            c.TAG_LINK, filters={"parent": ("in", names), "parenttype": ("in", [c.LEGACY_DOCUMENT, c.DOCUMENT])},
            fields=["name", "parenttype", "parentfield"],
        )
        if phase == "copy":
            for row in documents.values():
                if not frappe.db.exists(c.DOCUMENT, row.name):
                    frappe.get_doc({"doctype": c.DOCUMENT, c.OWNER_FIELD: c.PROVIDER, **row}).db_insert()
            for tag in tags:
                if tag.parenttype == c.LEGACY_DOCUMENT:
                    frappe.db.set_value(
                        c.TAG_LINK, tag.name, {"parenttype": c.DOCUMENT, "parentfield": c.TAGS_FIELD},
                        update_modified=False,
                    )
            for doctype, name, fieldname in dynamic_links:
                frappe.db.set_value(doctype, name, fieldname, c.DOCUMENT, update_modified=False)
                invalidate_distinct_link_doctypes(doctype, fieldname, c.DOCUMENT)
        if phase != "plan":
            for name in names:
                if frappe.db.get_value(c.DOCUMENT, name, c.OWNER_FIELD) != c.PROVIDER:
                    raise frappe.ValidationError(f"Managed Document is missing: {name}.")
            for tag in tags:
                if frappe.db.get_value(c.TAG_LINK, tag.name, ["parenttype", "parentfield"]) != (c.DOCUMENT, c.TAGS_FIELD):
                    raise frappe.ValidationError(f"Managed tag assignment is missing: {tag.name}.")
            if list(_dynamic_references(names)) or _open_tasks(revisions) != active_tasks:
                raise frappe.ValidationError("References or pending tasks changed during transfer.")
        if phase == "copy":
            frappe.db.commit()
            for name in names:
                frappe.clear_document_cache(c.DOCUMENT, name)
        report.update(
            documents=len(names), revisions=len(revisions), versions=len(versions),
            open_tasks=len(active_tasks), tags=len(tags), dynamic_links=len(dynamic_links),
        )
        return report
    except BaseException:
        if phase == "copy":
            frappe.db.rollback()
        raise
