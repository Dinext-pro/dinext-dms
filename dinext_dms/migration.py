"""Copy selected legacy attachments into the archive from a trusted bench command."""

import hashlib
from pathlib import Path

import frappe
from dinext_dms import is_enabled
from frappe.core.doctype.file.file import has_permission as legacy_file_has_permission

from dinext_dms import constants as c
from dinext_dms.access import check_target, document_allowed, require_document, roles
from dinext_dms.approvals import draft_lifecycle_actions
from dinext_dms.attachment_sources import (
    find_registration,
    local_attachment,
    read_local_attachment,
    source_evidence,
    source_key,
)
from dinext_dms.ingestion import ingest, validate_upload
from dinext_dms.link_rules import can_link_target
from dinext_dms.revisions import is_published_revision, submit_revision, was_published
from dinext_dms.target_records import target_creation


def _legacy_source(file, actor):
    if not file.is_private or not local_attachment(file):
        raise frappe.ValidationError("Select a private local File attached to a supported business record.")
    if not legacy_file_has_permission(file, "read", user=actor):
        raise frappe.PermissionError("You cannot read this attachment.")

    target = check_target(file.attached_to_doctype, file.attached_to_name, user=actor)
    if not target:
        raise frappe.PermissionError("You cannot migrate an attachment from this business record.")
    return target


def _read_original(file):
    content = read_local_attachment(file)
    return validate_upload(file.file_name, content), content


def _migration_mapping(source, company, category, target, digest):
    mapping = find_registration(source)
    if mapping and (
        mapping.category != category
        or mapping.company != company
        or mapping.primary_doctype != target.doctype
        or mapping.primary_name != target.name
        or str(mapping.primary_creation) != str(target_creation(target))
    ):
        raise frappe.ValidationError(
            "This attachment already has a migration record for another destination."
        )
    if mapping and mapping.original_sha256 and mapping.original_sha256 != digest:
        raise frappe.ValidationError("This attachment changed after the previous migration.")
    return mapping


def _migrate_one(name, company, category, *, actor, users, dry_run):
    source = frappe.get_doc("File", name, for_update=not dry_run)
    target = _legacy_source(source, actor)
    destination = frappe.get_doc(
        {
            "doctype": c.DOCUMENT,
            "owner": actor,
            c.OWNER_FIELD: c.PROVIDER,
            c.COMPANY: company,
            "category": category,
            c.TARGET_DOCTYPE: target.doctype,
            c.TARGET_NAME: target.name,
            c.TARGET_CREATION: target_creation(target),
        }
    )
    require_document(destination, "create")
    require_document(destination, "register")
    for user in users:
        if document_allowed(destination, user) and not legacy_file_has_permission(source, "read", user=user):
            raise frappe.PermissionError("The destination would grant access beyond the original attachment.")

    filename, content = _read_original(source)
    digest = hashlib.sha256(content).hexdigest()
    evidence = source_evidence(source, digest)
    mapping = _migration_mapping(source, company, category, target, digest)
    result = {
        "source_file": source.name,
        "sha256": digest,
        "file_creation": str(source.creation),
        "target_doctype": target.doctype,
        "target_name": target.name,
    }
    if mapping and was_published(mapping):
        return {
            **result,
            "status": "already_registered",
            "document": mapping.document,
            "revision": mapping.name,
        }
    if not mapping and not can_link_target(target, actor):
        raise frappe.PermissionError("You cannot migrate an attachment from this business record.")
    if dry_run:
        return {**result, "status": "eligible"}
    request_id = f"legacy-file-{hashlib.sha256(evidence.encode()).hexdigest()}"
    if not mapping:
        mapping = ingest(
            filename=filename,
            content=content,
            operation_id=request_id,
            title=Path(filename).stem[:140].strip() or filename[:140],
            company=company,
            category=category,
            primary_doctype=target.doctype,
            primary_name=target.name,
            source_evidence=evidence,
            source_attachment_key=source_key(source),
        )
    parent = frappe.get_doc(c.DOCUMENT, mapping.document, for_update=True)
    record = frappe.get_doc(c.REVISION, mapping.name, for_update=True)
    if draft_lifecycle_actions(parent, record)["can_submit"]:
        record = submit_revision(record.name, request_id)
    status = "registered" if is_published_revision(record) else "draft"
    return {**result, "status": status, "document": record.document, "revision": record.name}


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
