"""Current access and persistent identity of a source attachment."""

import json
from pathlib import Path

import frappe
from frappe import _
from frappe.core.doctype.file.file import has_permission

from dinext_dms import constants as c
from dinext_dms.identity import canonical_json, fingerprint
from dinext_dms.target_records import target_creation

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
        return source.read(c.MAX_FILE_SIZE + 1)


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


def find_registration(file):
    mapping = frappe.db.get_value(
        c.REVISION,
        {"source_attachment_key": source_key(file)},
        REGISTRATION_FIELDS,
        as_dict=True,
    )
    if mapping:
        return mapping

    # Older operator imports have immutable provenance but predate the unique key.
    for row in frappe.db.get_values(
        c.REVISION,
        {"revision_number": 1, "source_evidence": ["like", f'%"file":{canonical_json(file.name)},%']},
        REGISTRATION_FIELDS,
        as_dict=True,
    ):
        evidence = _evidence(row.source_evidence)
        if (
            evidence.get("source_type") == "File"
            and evidence.get("file") == file.name
            and evidence.get("creation") == str(file.creation)
        ):
            return row
    return None


def origin_allowed(document, target, user):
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
        and frappe.has_permission(target.doctype, "read", doc=target, user=user)
        and has_permission(file, "read", user=user)
    )
