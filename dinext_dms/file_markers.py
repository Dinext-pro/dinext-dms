"""Maintain the File checkbox from actual attachments to managed documents."""

import frappe
from frappe.utils import cint

from dinext_dms import constants as c
from dinext_dms.access import is_managed_name
from dinext_dms.attachment_sources import attached_document, registered_documents, source_file

IS_DMS = "custom_dinext_is_dms"
_FILE_FIELDS = [
    "name", "creation", "is_folder", "is_private", "file_url", "file_name",
    "attached_to_doctype", "attached_to_name", IS_DMS,
]
_SOURCE_FIELDS = (
    "source_evidence", "source_attachment_key", "original_sha256", "document",
    "primary_doctype", "primary_name", "primary_creation",
)


def _qualifies(file, *, check_source=True, current=False):
    direct = attached_document(file)
    if direct and is_managed_name(direct[0]):
        return True
    return check_source and any(is_managed_name(name) for name in registered_documents(file, current=current))


def validate_file(file, method=None):
    if not file.is_folder and file.meta.has_field(IS_DMS):
        file.set(IS_DMS, int(_qualifies(file, check_source=not file.is_new(), current=True)))


def _locked_file(name):
    return frappe.db.get_value("File", name, _FILE_FIELDS, as_dict=True, for_update=True)


def _sync(file):
    value = int(_qualifies(file, current=True))
    if cint(file.get(IS_DMS)) != value:
        frappe.db.set_value("File", file.name, IS_DMS, value, update_modified=False)
    return value


def _refresh(name):
    if name and (file := _locked_file(name)) and not file.is_folder:
        return _sync(file)
    return None


def file_db_change(file, method=None):
    if file.is_folder or not file.meta.has_field(IS_DMS):
        return
    # db_set writes only its argument fields and skips validate. Its before_change
    # event distinguishes that path from ordinary saves, which also call on_change.
    if method == "before_change":
        file.flags.dinext_refresh_file_marker = True
    elif file.flags.pop("dinext_refresh_file_marker", False):
        if (value := _refresh(file.name)) is not None:
            file.set(IS_DMS, value)


def _refresh_attachments(doctype, names):
    if names:
        filters = {"attached_to_doctype": doctype, "attached_to_name": ("in", sorted(names)), "is_folder": 0}
        for name in frappe.get_all("File", filters, pluck="name", order_by="name"):
            _refresh(name)


def refresh_registered_sources(revisions):
    for name in sorted({source_file(row) for row in revisions if row} - {None}):
        _refresh(name)


def _has_attach_value(doc):
    fields = doc.meta.get("fields", {"fieldtype": ["in", ["Attach", "Attach Image"]]})
    return any(doc.get(field.fieldname) for field in fields)


def revision_changed(doc, method=None):
    if not frappe.get_meta("File").has_field(IS_DMS):
        return
    old = doc.get_doc_before_save()
    if method == "after_delete" or not old or any(old.get(key) != doc.get(key) for key in _SOURCE_FIELDS):
        refresh_registered_sources((old, doc))
    if method == "after_delete" or (old and old.document != doc.document) or _has_attach_value(doc):
        _refresh_attachments(c.REVISION, {doc.name})


def _native_versions(doc):
    return {row.name: (row.attachment, row.preview_attachment) for row in doc.get("versions") or ()}


def document_changed(doc, method=None):
    if not frappe.get_meta("File").has_field(IS_DMS):
        return
    old = doc.get_doc_before_save()
    provider = doc.get(c.OWNER_FIELD)
    if provider != c.PROVIDER and (not old or old.get(c.OWNER_FIELD) != c.PROVIDER):
        return
    owner_changed = method == "after_delete" or bool(old and old.get(c.OWNER_FIELD) != provider)
    before = _native_versions(old) if old else {}
    after = {} if method == "after_delete" else _native_versions(doc)
    changed = {name for name in before.keys() | after.keys() if owner_changed or before.get(name) != after.get(name)}
    _refresh_attachments("Document Version", changed)
    if owner_changed or _has_attach_value(doc):
        # Frappe can claim an unattached File directly in SQL when saving an Attach field.
        _refresh_attachments(c.DOCUMENT, {doc.name})
    if owner_changed:
        revisions = frappe.get_all(c.REVISION, {"document": doc.name}, ["name", "source_evidence"])
        _refresh_attachments(c.REVISION, {row.name for row in revisions})
        _refresh_attachments(c.VERSION, set(frappe.get_all(c.VERSION, {"document": doc.name}, pluck="name")))
        refresh_registered_sources(revisions)


def version_changed(doc, method=None):
    if not frappe.get_meta("File").has_field(IS_DMS):
        return
    old = doc.get_doc_before_save()
    if doc.doctype == "Document Version":
        if doc.parenttype == c.DOCUMENT and (is_managed_name(doc.parent) or (old and is_managed_name(old.parent))):
            _refresh_attachments(doc.doctype, {doc.name})
    elif method == "after_delete" or (old and old.document != doc.document) or _has_attach_value(doc):
        _refresh_attachments(c.VERSION, {doc.name})


def reconcile(dry_run=True, file_names=None):
    """Preview or apply corrections with bench execute. Folders keep their editors' choices."""
    frappe.only_for("System Manager")
    if not isinstance(dry_run, bool):
        raise frappe.ValidationError(frappe._("dry_run must be a JSON boolean."))
    result = {"dry_run": dry_run, "checked": 0, "to_mark": 0, "to_clear": 0}
    filters = [["is_folder", "=", 0]]
    source_names = None
    if file_names is not None:
        if not isinstance(file_names, (list, tuple)) or any(not isinstance(name, str) or not name for name in file_names):
            raise frappe.ValidationError(frappe._("Supply a list of File names."))
        if not file_names:
            return result
        filters.append(["name", "in", sorted(set(file_names))])
    else:
        sources = frappe.get_all(c.REVISION, {"source_evidence": ("is", "set")}, ["source_evidence"])
        source_names = {source_file(row) for row in sources}

    after = ""
    while files := frappe.get_all(
        "File", [*filters, ["name", ">", after]], _FILE_FIELDS, order_by="name", limit_page_length=250,
    ):
        for file in files:
            result["checked"] += 1
            marked = cint(file.get(IS_DMS))
            expected = int(_qualifies(file, check_source=source_names is None or file.name in source_names))
            if expected == marked:
                continue
            if not dry_run:
                # Only lock candidates for correction and recheck them after acquiring the lock.
                file = _locked_file(file.name)
                if not file or file.is_folder:
                    continue
                marked, expected = cint(file.get(IS_DMS)), _sync(file)
            if marked != expected:
                result["to_mark" if expected else "to_clear"] += 1
        after = files[-1].name
    return result
