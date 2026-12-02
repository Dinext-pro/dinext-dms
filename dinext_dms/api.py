"""Supported entry points for the Dinext document workspace."""

from pathlib import PurePath
from subprocess import SubprocessError
from urllib.parse import quote

import frappe
from frappe import _
from frappe.utils import cint
from werkzeug.wrappers import Response

from dinext_dms import approvals, catalog, thumbnails
from dinext_dms import constants as c
from dinext_dms.access import require_document, require_revision
from dinext_dms.ingestion import ingest as store_revision
from dinext_dms.processing import enqueue_processing
from dinext_dms.storage import read_blob, version_for
from dinext_dms.revisions import (
    allow_revision_write,
    assert_working,
    lock_revision,
    read_original,
    submit_revision as publish_draft,
)


@frappe.whitelist(methods=["GET"])
def options():
    return catalog.options()


@frappe.whitelist(methods=["GET"])
def list_documents(
    scope="effective", query="", company=None, category=None, target_doctype=None, target_name=None, start=0
):
    return catalog.list_documents(
        scope=scope,
        query=query,
        company=company,
        category=category,
        target_doctype=target_doctype,
        target_name=target_name,
        start=max(0, min(cint(start), 100000)),
    )


@frappe.whitelist(methods=["GET"])
def get_document(document: str):
    return catalog.detail(document)


@frappe.whitelist(methods=["POST"])
def ingest(
    operation_id: str,
    title: str,
    document_number=None,
    document=None,
    company=None,
    category=None,
    management_mode=None,
    primary_doctype=None,
    primary_name=None,
    reuse_revision=None,
    field_values=None,
):
    uploaded = frappe.request.files.get("file")
    if uploaded and not reuse_revision:
        filename, content = uploaded.filename, uploaded.stream.read(c.MAX_FILE_SIZE + 1)
    elif not uploaded and reuse_revision and document:
        reused = frappe.get_doc(c.REVISION, reuse_revision)
        if reused.document != document:
            frappe.throw(_("The revision does not belong to this document."), frappe.PermissionError)
        require_document(frappe.get_doc(c.DOCUMENT, document), "edit")
        require_revision(reused)
        filename, content = read_original(reused)
    else:
        frappe.throw(_("Select an original or reuse a revision of this document."))
    revision = store_revision(
        filename=filename,
        content=content,
        operation_id=operation_id,
        title=title,
        document_number=document_number,
        document=document,
        company=company,
        category=category,
        primary_doctype=primary_doctype,
        primary_name=primary_name,
        field_values=field_values,
        ocr_source_revision=reuse_revision,
    )
    return catalog.revision_view(revision)


@frappe.whitelist(methods=["POST"])
def request_review(revision: str, operation_id: str, expected_workflow: str | None = None,
                   transition_uuid: str | None = None, comment: str | None = None):
    return catalog.revision_view(approvals.request_review(revision, operation_id, expected_workflow, transition_uuid, comment))


@frappe.whitelist(methods=["POST"])
def submit_revision(revision: str, operation_id: str):
    return catalog.revision_view(publish_draft(revision, operation_id))


@frappe.whitelist(methods=["POST"])
def register_archive_revision(revision: str, operation_id: str):
    return submit_revision(revision, operation_id)


@frappe.whitelist(methods=["POST"])
def discard_draft(revision: str):
    parent, record = lock_revision(revision)
    require_document(parent, "edit")
    require_revision(record, parent=parent)
    assert_working(parent, record)
    from dinext_dms.revisions import can_discard_revision

    if not can_discard_revision(record):
        frappe.throw(_("Only a draft or a revision awaiting its effective date can be discarded."))
    if not record.approval_outcome:
        record.workflow_state = c.WITHDRAWN
    record.publication_status = c.WITHDRAWN
    with allow_revision_write(mode="discard"):
        record.save(ignore_permissions=True)
    return catalog.revision_view(record)


@frappe.whitelist(methods=["POST"])
def link(document: str, target_doctype: str, target_name: str, revision=None, relation="Related"):
    return {"name": catalog.link(document, target_doctype, target_name, revision, relation)}


@frappe.whitelist(methods=["POST"])
def unlink(document: str, reference: str):
    catalog.unlink(document, reference)


@frappe.whitelist(methods=["GET"])
def read_revision(revision: str, representation: str = "original"):
    record = frappe.get_doc(c.REVISION, revision)
    require_revision(record)
    if representation in ("original", "inline"):
        filename, content = read_original(record)
        content_type = "application/octet-stream"
        disposition = "attachment"
        if representation == "inline":
            extension = PurePath(filename).suffix.lstrip(".").lower()
            if extension not in c.INLINE_PREVIEW_TYPES:
                frappe.throw(_("The preview is not ready."), frappe.DoesNotExistError)
            content_type = c.INLINE_PREVIEW_TYPES[extension]
            disposition = "inline"
    elif representation in ("preview", "thumbnail"):
        version = version_for(record.document, record.source_version_id)
        if version.file_checksum != record.original_sha256 or version.original_id != record.original_file:
            frappe.throw(_("The preview does not match this revision."), frappe.PermissionError)
        filename, content, content_type = _preview_representation(version, representation)
        disposition = "inline"
    else:
        frappe.throw(_("Unknown document representation."))
    response = Response(content, content_type=content_type)
    response.headers["Content-Disposition"] = (
        f"{disposition}; filename=document{PurePath(filename).suffix.lower()}; filename*=UTF-8''{quote(filename)}"
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "sandbox"
    return response


def _preview_representation(version, representation):
    if version.preview_checksum:
        kind, checksum = "preview", version.preview_checksum
    elif PurePath(version.file_name).suffix.lower() == ".pdf":
        kind, checksum = "original", version.file_checksum
    else:
        frappe.throw(_("The preview is not ready."), frappe.DoesNotExistError)

    filename = PurePath(version.file_name).stem
    cache_key = f"dinext-dms-thumbnail:v1:{version.name}:{checksum}"
    if representation == "thumbnail":
        cached = frappe.cache.get_value(cache_key, expires=True)
        if cached is not None:
            return f"{filename}.png", cached, "image/png"

    content = read_blob(version.name, kind, checksum)
    if not content.startswith(b"%PDF-"):
        frappe.throw(_("The preview is not ready."), frappe.DoesNotExistError)
    if representation == "preview":
        return f"{filename}.pdf", content, "application/pdf"

    try:
        thumbnail = thumbnails.render(content)
    except (OSError, SubprocessError):
        frappe.throw(_("The preview is not ready."), frappe.DoesNotExistError)
    frappe.cache.set_value(cache_key, thumbnail, expires_in_sec=3600)
    return f"{filename}.png", thumbnail, "image/png"


@frappe.whitelist(methods=["POST"])
def retry_processing(revision: str):
    parent, record = lock_revision(revision)
    require_document(parent, "edit")
    require_revision(record, parent=parent)
    enqueue_processing(record.document, record.source_version_id, retry=True)
