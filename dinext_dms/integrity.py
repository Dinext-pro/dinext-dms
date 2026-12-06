"""Verify managed files, revision pointers and decision records after restoring a site."""

import frappe

from dinext_dms import constants as c
from dinext_dms.revisions import is_published_revision, verify_snapshot
from dinext_dms.versions import version_fields, version_filters


def verify_recovery():
    frappe.only_for("System Manager")
    issues = []
    count = 0
    for name in frappe.get_all(
        c.DOCUMENT, filters={c.OWNER_FIELD: c.PROVIDER}, pluck="name"
    ):
        parent = frappe.get_doc(c.DOCUMENT, name)
        for field in (c.EFFECTIVE, c.WORKING):
            pointer = parent.get(field)
            if not pointer:
                continue
            revision = frappe.db.get_value(
                c.REVISION, pointer, ["document", "workflow_state", "docstatus", "sealed_at", "publication_status",
                                      "approval_outcome", "review_requested", "superseded_by"], as_dict=True
            )
            if (
                not revision or revision.document != name
                or (field == c.EFFECTIVE and (not revision.sealed_at or not is_published_revision(revision)))
            ):
                issues.append({"document": name, "revision": pointer, "check": field})

        for revision in frappe.get_all(
            c.REVISION, filters={"document": name, "sealed_at": ("is", "set")}, pluck="name"
        ):
            record = frappe.get_doc(c.REVISION, revision)
            count += 1
            try:
                verify_snapshot(parent, record)
            except (OSError, frappe.ValidationError, frappe.DoesNotExistError):
                issues.append({"revision": revision, "check": "content"})
            # Finalization clears the request flag but preserves the approval operation key.
            # Older Controlled revisions can also have approval history without an operation key.
            if record.workflow_state != c.SUBMITTED and (
                record.review_requested or record.review_key or record.management_mode == c.CONTROLLED
            ):
                filters = {"reference_doctype": c.REVISION, "reference_name": revision}
                for source in ("Workflow Process", "Workflow Task"):
                    if not frappe.db.exists(source, filters):
                        issues.append({"revision": revision, "check": source})

        for row in frappe.get_all(
            c.REFERENCE,
            filters={"document": name},
            fields=["name", "revision", "target_doctype", "target_name"],
        ):
            if not frappe.db.exists(row.target_doctype, row.target_name):
                issues.append({"reference": row.name, "check": "business context"})
            if row.revision and frappe.db.get_value(c.REVISION, row.revision, "document") != name:
                issues.append({"reference": row.name, "check": "pinned revision"})
    return {"sealed_revisions": count, "issues": issues}


def recovery_manifest(documents):
    """Capture stable decision evidence and verify the files against their recorded hashes."""
    from dinext_dms.storage import read_verified_blob

    frappe.only_for("System Manager")
    if isinstance(documents, str):
        documents = frappe.parse_json(documents)
    if not isinstance(documents, list) or any(not isinstance(name, str) for name in documents):
        raise ValueError("Expected a list of managed document names")
    evidence = []
    for name in sorted(set(documents)):
        parent = frappe.get_doc(c.DOCUMENT, name)
        if parent.get(c.OWNER_FIELD) != c.PROVIDER:
            raise ValueError("Expected a managed DMS document")
        revisions = frappe.get_all(c.REVISION, filters={"document": name}, fields=[
            "name", "revision_number", "predecessor", "superseded_by", "workflow_state", "approval_outcome",
            "publication_status", "docstatus", "effective_date", "sealed_at", "source_version_id",
            "original_sha256", "content_fingerprint",
        ], order_by="revision_number, name")
        for row in revisions:
            if row.sealed_at:
                verify_snapshot(parent, frappe.get_doc(c.REVISION, row.name))
        source = {"reference_doctype": c.REVISION, "reference_name": ("in", [row.name for row in revisions])}
        versions = frappe.get_all(
            c.VERSION, filters=version_filters(name),
            fields=version_fields("name", "original_id", "file_name", "file_checksum", "preview_checksum"),
            order_by="name",
        )
        for version in versions:
            for kind, checksum in (("original", version.file_checksum), ("preview", version.preview_checksum)):
                if checksum:
                    read_verified_blob(version.name, kind, checksum)
        evidence.append({
            "document": name, "effective": parent.get(c.EFFECTIVE), "working": parent.get(c.WORKING),
            "revisions": revisions, "versions": versions,
            "references": frappe.get_all(c.REFERENCE, filters={"document": name}, fields=[
                "name", "target_doctype", "target_name", "target_creation", "revision", "relation",
            ], order_by="name"),
            "processes": frappe.get_all("Workflow Process", filters=source, fields=[
                "name", "reference_name", "workflow", "definition_revision", "status",
                "current_state", "entered_states", "started_by",
            ], order_by="name"),
            "tasks": frappe.get_all("Workflow Task", filters=source, fields=[
                "name", "reference_name", "workflow_process", "approval_round_id", "status", "workflow_state",
                "approver", "action", "transition_uuid", "vote_comment", "performed_by", "performed_as",
                "completed_at", "completion_source", "round_status", "policy", "threshold",
            ], order_by="name"),
        })
    return evidence


def _managed_files():
    for version in frappe.get_all(
        c.VERSION, filters=version_filters(), fields=version_fields("name", "document", "file_checksum", "preview_checksum"),
    ):
        for kind, digest in (("original", version.file_checksum), ("preview", version.preview_checksum)):
            if digest:
                yield version, kind, digest


def check_managed_archive():
    from document_management.frappe_document_management.utils import file_crypto
    from dinext_dms.storage import read_verified_blob

    recovery = verify_recovery()
    issues = []
    for issue in recovery["issues"]:
        issues.append({**issue, "severity": "error", "code": "managed_revision", "message": issue["check"]})
    encrypt = file_crypto.file_encryption_enabled()
    for record, kind, digest in _managed_files():
        details = {"document": record.document, "version": record.name, "field": kind}
        try:
            _content, encoded = read_verified_blob(record.name, kind, digest)
            if encrypt and not encoded:
                issues.append({**details, "severity": "warning", "code": "unencrypted_file",
                                         "message": frappe._("File is stored without encryption.")})
        except (OSError, frappe.DoesNotExistError, frappe.ValidationError):
            issues.append({**details, "severity": "error", "code": "managed_file_integrity",
                                     "message": frappe._("Document content failed its integrity check.")})
    return {
        "documents_checked": frappe.db.count(c.DOCUMENT, {c.OWNER_FIELD: c.PROVIDER}),
        "versions_checked": frappe.db.count(c.VERSION, version_filters()),
        "issues": issues,
    }


def encrypt_existing_documents():
    from frappe.utils.synchronization import filelock

    with filelock("dinext-dms-existing-file-encryption"):
        return _encrypt_existing_documents()


def _encrypt_existing_documents():
    from document_management.frappe_document_management.utils import file_crypto
    from dinext_dms.storage import _blob_path, _raw_checksum, read_blob

    result = file_crypto.encrypt_existing_documents()
    if result.get("disabled"):
        return result
    for record, kind, digest in _managed_files():
        try:
            path = _blob_path(record.name, kind, digest)
            if _raw_checksum(path) == digest:
                changed = file_crypto.encrypt_path_at_rest(path, known_plaintext=True)
            else:
                read_blob(record.name, kind, digest)
                changed = False
            result["encrypted" if changed else "skipped"] += 1
        except (OSError, frappe.DoesNotExistError, frappe.ValidationError):
            result["failed"] += 1
            frappe.log_error(title="DMS revision encryption", message=frappe.get_traceback())
    return result


@frappe.whitelist(methods=["POST"])
def enqueue_encrypt_existing_documents():
    from document_management.frappe_document_management.utils.file_crypto import file_encryption_enabled

    frappe.only_for("System Manager")
    if not file_encryption_enabled():
        frappe.throw(frappe._("Enable file encryption at rest in Document Management Settings first."))
    job = frappe.enqueue(encrypt_existing_documents, queue="long", timeout=7200, enqueue_after_commit=True,
                         job_id="dinext-dms-encrypt-existing", deduplicate=True)
    return {"job_id": getattr(job, "id", None)}
