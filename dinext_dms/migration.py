"""Copy selected legacy attachments into the archive from a trusted bench command."""

import hashlib
from pathlib import Path

import frappe
from document_management.managed import is_enabled
from frappe.core.doctype.file.file import has_permission as legacy_file_has_permission

from dinext_dms import constants as c
from dinext_dms.access import check_target, document_allowed, require_document, roles
from dinext_dms.identity import canonical_json, fingerprint
from dinext_dms.ingestion import ingest, validate_upload
from dinext_dms.revisions import register_archive

MAPPING_FIELDS = (
    "name",
    "document",
    "workflow_state",
    "management_mode",
    "category",
    "company",
    "primary_doctype",
    "primary_name",
    "primary_creation",
)


def _legacy_source(file, actor):
    if (
        file.is_folder
        or not file.is_private
        or not (file.file_url or "").startswith("/private/files/")
        or file.attached_to_doctype not in c.TARGET_TYPES
        or not file.attached_to_name
    ):
        raise frappe.ValidationError("Select a private local File attached to a supported business record.")
    if not legacy_file_has_permission(file, "read", user=actor):
        raise frappe.PermissionError("You cannot read this attachment.")

    target = check_target(file.attached_to_doctype, file.attached_to_name, user=actor, permission="write")
    if not target:
        raise frappe.PermissionError("You cannot migrate an attachment from this business record.")
    return target


def _read_original(file):
    path = Path(file.get_full_path()).resolve()
    private_root = Path(frappe.get_site_path("private", "files")).resolve()
    if not path.is_relative_to(private_root) or not path.is_file():
        raise frappe.ValidationError("The original must be a local private file.")
    with path.open("rb") as source:
        content = source.read(c.MAX_FILE_SIZE + 1)
    return validate_upload(file.file_name, content), content


def _migration_mapping(evidence, company, category, target):
    mapping = frappe.db.get_value(
        c.REVISION,
        {"source_evidence": evidence},
        MAPPING_FIELDS,
        as_dict=True,
    )
    if mapping and (
        mapping.management_mode != c.ARCHIVE
        or mapping.category != category
        or mapping.company != company
        or mapping.primary_doctype != target.doctype
        or mapping.primary_name != target.name
        or str(mapping.primary_creation) != str(target.creation)
        or mapping.workflow_state not in (c.DRAFT, c.REGISTERED)
    ):
        raise frappe.ValidationError(
            "This attachment already has a migration record for another destination."
        )
    return mapping


def _migrate_one(name, company, category, *, actor, users, dry_run):
    source = frappe.get_doc("File", name, for_update=not dry_run)
    target = _legacy_source(source, actor)
    destination = frappe._dict(
        {
            c.MANAGEMENT_MODE: c.ARCHIVE,
            c.COMPANY: company,
            "category": category,
            c.TARGET_DOCTYPE: target.doctype,
            c.TARGET_NAME: target.name,
            c.TARGET_CREATION: target.creation,
        }
    )
    require_document(destination, "edit")
    require_document(destination, "register")
    for user in users:
        if document_allowed(destination, user) and not legacy_file_has_permission(source, "read", user=user):
            raise frappe.PermissionError("The destination would grant access beyond the original attachment.")

    filename, content = _read_original(source)
    provenance = {
        "source_type": "File",
        "site": frappe.local.site,
        "file": source.name,
        "creation": str(source.creation),
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    evidence = canonical_json(provenance)
    mapping = _migration_mapping(evidence, company, category, target)
    result = {
        "source_file": source.name,
        "sha256": provenance["sha256"],
        "file_creation": provenance["creation"],
        "target_doctype": target.doctype,
        "target_name": target.name,
    }
    if mapping and mapping.workflow_state == c.REGISTERED:
        return {
            **result,
            "status": "already_registered",
            "document": mapping.document,
            "revision": mapping.name,
        }
    if dry_run:
        return {**result, "status": "eligible"}
    request_id = f"legacy-file-{fingerprint(provenance)}"
    if not mapping:
        mapping = ingest(
            filename=filename,
            content=content,
            operation_id=request_id,
            title=Path(filename).stem[:140].strip() or filename[:140],
            company=company,
            category=category,
            management_mode=c.ARCHIVE,
            primary_doctype=target.doctype,
            primary_name=target.name,
            source_evidence=evidence,
        )
    registered = register_archive(mapping.name, request_id)
    return {**result, "status": "registered", "document": registered.document, "revision": registered.name}


def migrate_selected(file_names, category, company, dry_run=True):
    """Preview or migrate an explicit list of File names using bench execute."""
    actor = frappe.session.user
    if not is_enabled() or (actor != "Administrator" and "System Manager" not in roles(actor)):
        raise frappe.PermissionError("Managed archive migration requires a system manager.")
    if not frappe.db.get_value("User", actor, "enabled"):
        raise frappe.PermissionError("Managed archive migration requires an enabled user.")
    if (
        not isinstance(file_names, (list, tuple))
        or not file_names
        or any(not isinstance(name, str) or not name.strip() for name in file_names)
    ):
        raise frappe.ValidationError("Supply the names of the attachments to migrate.")
    if not isinstance(dry_run, bool):
        raise frappe.ValidationError("dry_run must be a JSON boolean.")

    users = frappe.get_all("User", filters={"enabled": 1}, pluck="name")
    try:
        return [
            _migrate_one(name, company, category, actor=actor, users=users, dry_run=dry_run)
            for name in sorted({name.strip() for name in file_names})
        ]
    except Exception:
        if not dry_run:
            frappe.db.rollback()
        raise
