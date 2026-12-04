"""Expose a single authorized standalone card through the upstream provider."""

import frappe
from frappe import _

from document_management.frappe_document_management.page.document_management_console import (
    document_management_console as native,
)
from document_management.frappe_document_management.utils.document_provider import get_standalone_document

from dinext_dms.console_models import StandaloneDocumentResponse, StandaloneMetadata


def detail(name, version=None) -> StandaloneDocumentResponse:
    document = get_standalone_document(name)
    document.check_permission("read")
    if document.is_deleted:
        frappe.throw(_("Document is unavailable."), frappe.DoesNotExistError)
    versions = native.get_document_versions(name)
    selected = next((row for row in versions if row["name"] == version), None) if version else (
        versions[0] if versions else None
    )
    if version and not selected:
        frappe.throw(_("Document is unavailable."), frappe.DoesNotExistError)
    original = next((row for row in document.versions if selected and row.name == selected["name"]), None)
    metadata: StandaloneMetadata = {
        "name": document.name, "document_name": document.title, "document_code": document.document_code,
        "category": document.category, "status": document.status, "ocr_status": document.ocr_status,
        "parties": document.party_name, "use_native_actions": True,
    }
    if selected:
        metadata.update({
            "revision": selected["name"], "version": selected["version_number"],
            "original_file": original.attachment, "original_download": selected["download_url"],
            "document_file": original.preview_attachment or original.attachment,
            "document_download": selected["preview_url"] or (
                native.document_file_url(name, "Original", attachment=False, version_name=selected["name"])
                if original.attachment else None
            ),
            "ocr_status": selected["ocr_status"], "is_markdown": original.is_markdown,
        })
    return {"standalone": metadata, "versions": versions}
