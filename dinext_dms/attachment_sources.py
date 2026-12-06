"""Current access and persistent identity of a source attachment."""

import json
from pathlib import Path

import frappe
from frappe import _
from frappe.core.api.file import get_max_file_size
from frappe.core.doctype.file.file import has_permission

from dinext_dms import constants as c
from dinext_dms.identity import canonical_json, fingerprint
from dinext_dms.target_records import target_creation, target_meta

REGISTRATION_FIELDS = (
    "name",
    "document",
    "workflow_state",
    "docstatus",
    "approval_outcome",
    "publication_status",
    "superseded_by",
    "review_requested",
    "category",
    "company",
    "primary_doctype",
    "primary_name",
    "primary_creation",
    "original_sha256",
    "source_evidence",
)


def local_attachment(file):
    prefix = "/private/files/" if file.is_private else "/files/"
    return (
        not file.is_folder
        and (file.file_url or "").startswith(prefix)
        and bool(file.attached_to_doctype)
        and bool(file.attached_to_name and file.file_name)
    )


def read_local_attachment(file):
    directory = "private" if file.is_private else "public"
    root = Path(frappe.get_site_path(directory, "files")).resolve()
    path = Path(file.get_full_path()).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise frappe.ValidationError(_("The original must be a local attachment."))
    with path.open("rb") as source:
        return source.read(get_max_file_size() + 1)


def source_key(file):
    return fingerprint([file.name, str(file.creation)])


def source_evidence(file, sha256):
    return canonical_json(
        {
            "source_type": "File",
            "site": frappe.local.site,
            "file": file.name,
            "creation": str(file.creation),
            "sha256": sha256,
        }
    )


def _evidence(value):
    try:
        result = json.loads(value)
    except (TypeError, ValueError):
        return {}
    return result if isinstance(result, dict) else {}


def attached_document(file):
    """Return the Document and optional revision owning this physical attachment."""
    doctype, name = file.attached_to_doctype, file.attached_to_name
    if file.is_folder or not name:
        return None
    if doctype == c.DOCUMENT:
        return name, None
    if doctype == "Document Version":
        row = frappe.db.get_value(
            doctype, {"name": name, "parenttype": c.DOCUMENT, "parentfield": "versions"},
            ["name", "parent", "attachment", "preview_attachment"], as_dict=True,
        )
        if row and file.file_url and file.file_url in {row.attachment, row.preview_attachment}:
            return row.parent, row.name
    elif doctype == c.REVISION:
        return frappe.db.get_value(c.REVISION, name, ["document", "name"])
    elif doctype == c.VERSION:
        if document := frappe.db.get_value(c.VERSION, name, "document"):
            revision = frappe.db.get_value(c.REVISION, {"document": document, "source_version_id": name}, "name")
            return document, revision
    return None


def _registrations(file, *, current=False, same_context=False):
    mapping = frappe.db.get_value(
        c.REVISION, {"source_attachment_key": source_key(file)}, REGISTRATION_FIELDS,
        as_dict=True, for_update=current,
    )
    if mapping:
        yield mapping

    # Older operator imports have immutable provenance but predate the unique key.
    filters = {
        "revision_number": 1,
        "source_attachment_key": ("is", "not set"),
        "source_evidence": ("is", "set"),
    }
    if same_context:
        filters.update(primary_doctype=file.attached_to_doctype, primary_name=file.attached_to_name)
    else:
        filters["source_evidence"] = ["like", f'%"file":{canonical_json(file.name)},%']
    for row in frappe.db.get_values(c.REVISION, filters, REGISTRATION_FIELDS, as_dict=True):
        evidence = _evidence(row.source_evidence)
        if (evidence.get("source_type") == "File" and evidence.get("file") == file.name
                and evidence.get("creation") == str(file.creation)):
            yield row


def find_registration(file):
    return next(_registrations(file), None)


def registered_documents(file, *, current=False):
    """Verify local File identity, immutable import evidence and the original business record."""
    if not local_attachment(file):
        return
    for row in _registrations(file, current=current, same_context=True):
        evidence = _evidence(row.source_evidence)
        if (evidence.get("source_type") != "File" or evidence.get("file") != file.name
                or evidence.get("creation") != str(file.creation) or not row.original_sha256
                or evidence.get("sha256") != row.original_sha256
                or (row.primary_doctype, row.primary_name) != (file.attached_to_doctype, file.attached_to_name)):
            continue
        meta = target_meta(row.primary_doctype)
        if meta:
            creation = meta.creation if meta.issingle else frappe.db.get_value(
                row.primary_doctype, row.primary_name, "creation"
            )
            if creation and str(creation) == str(row.primary_creation):
                yield row.document


def source_file(revision):
    evidence = _evidence(revision.get("source_evidence"))
    if evidence.get("source_type") == "File" and isinstance(evidence.get("file"), str):
        return evidence["file"]
    return None


def origin_allowed(document, target, user, *, require_target_read=True):
    if not document.get("name"):
        return True
    revision = frappe.db.get_value(
        c.REVISION,
        {"document": document.name, "revision_number": 1},
        ["source_evidence", "source_attachment_key", "primary_doctype", "primary_name", "primary_creation"],
        as_dict=True,
    )
    if not revision or not (revision.source_evidence or revision.source_attachment_key):
        return True
    evidence = _evidence(revision.source_evidence)
    if evidence.get("source_type") != "File" or not evidence.get("file") or not evidence.get("creation"):
        return False
    if (
        not target
        or (revision.primary_doctype, revision.primary_name) != (target.doctype, target.name)
        or str(revision.primary_creation) != str(target_creation(target))
    ):
        return False
    try:
        file = frappe.get_doc("File", evidence["file"])
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return False
    return (
        str(file.creation) == evidence["creation"]
        and (not revision.source_attachment_key or revision.source_attachment_key == source_key(file))
        and (file.attached_to_doctype, file.attached_to_name) == (target.doctype, target.name)
        and local_attachment(file)
        and (not require_target_read or frappe.has_permission(target.doctype, "read", doc=target, user=user))
        and has_permission(file, "read", user=user)
    )
