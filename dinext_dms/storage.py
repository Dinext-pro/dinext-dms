"""Store revision content independently of Frappe's web-accessible File paths."""

import hashlib
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

import frappe
from frappe import _
from document_management.frappe_document_management.utils.document_provider import provider_write

from dinext_dms import constants as c

_MAX_SIZES = {"original": c.MAX_FILE_SIZE, "preview": 100 * 1024 * 1024}
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _blob_path(version_name, kind, checksum):
    if (
        kind not in _MAX_SIZES
        or not isinstance(version_name, str)
        or not version_name
        or not isinstance(checksum, str)
        or not _DIGEST.fullmatch(checksum)
    ):
        raise frappe.ValidationError(_("Invalid document content identity."))
    identifier = hashlib.sha256(version_name.encode()).hexdigest()
    return Path(frappe.get_site_path("private", "dinext_dms", identifier, f"{kind}-{checksum}"))


def read_blob(version_name, kind, checksum):
    path = _blob_path(version_name, kind, checksum)
    try:
        with path.open("rb") as stream:
            content = stream.read(_MAX_SIZES[kind] + 1)
    except FileNotFoundError as exc:
        raise frappe.DoesNotExistError(_("Document content is unavailable.")) from exc
    if len(content) > _MAX_SIZES[kind] or hashlib.sha256(content).hexdigest() != checksum:
        raise frappe.ValidationError(_("Document content failed its integrity check."))
    return content


def write_blob(version_name, kind, content):
    if kind not in _MAX_SIZES or not isinstance(content, bytes) or not 0 < len(content) <= _MAX_SIZES[kind]:
        raise frappe.ValidationError(_("Invalid document content size."))
    checksum = hashlib.sha256(content).hexdigest()
    path = _blob_path(version_name, kind, checksum)
    path.parent.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary_path = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary_path, path)
        except FileExistsError:
            read_blob(version_name, kind, checksum)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return checksum


def remove_blob(version_name, kind, checksum):
    """Remove a newly created blob after its owning transaction rolls back."""
    _blob_path(version_name, kind, checksum).unlink(missing_ok=True)


def version_for(document, version_name, *, for_update=False):
    version = frappe.db.get_value(
        c.VERSION,
        {"name": version_name, "document": document},
        ["name", "file_name", "file_checksum", "file_size", "original_id", "preview_checksum",
         "preview_status", "ocr_status", "ocr_content"],
        as_dict=True,
        for_update=for_update,
    )
    if not version:
        raise frappe.DoesNotExistError(_("Document version is unavailable."))
    return version


def append_version(document, filename, content):
    if document.is_new():
        with provider_write(c.PROVIDER):
            document.insert(ignore_permissions=True)

    checksum = hashlib.sha256(content).hexdigest()
    version_name = frappe.db.get_value(
        c.VERSION, {"document": document.name, "file_checksum": checksum}, "name", for_update=True
    )
    if version_name:
        version = version_for(document.name, version_name)
        read_blob(version.name, "original", version.file_checksum)
        return version

    version = frappe.get_doc({
        "doctype": c.VERSION,
        "document": document.name,
        "file_name": filename,
        "file_checksum": checksum,
        "file_size": len(content),
        "original_id": frappe.generate_hash(length=24),
        "ocr_status": "Pending",
        "preview_status": "Pending",
    }).insert(ignore_permissions=True, set_name=frappe.generate_hash(length=24))
    write_blob(version.name, "original", content)
    # Each fresh version has its own identity, including when two documents share the same bytes.
    frappe.db.after_rollback.add(lambda: remove_blob(version.name, "original", checksum))
    return version


def version_content(document, version_name):
    version = version_for(document, version_name)
    return {
        "checksum": version.file_checksum,
        "text": version.ocr_content or "",
        "ocr_status": version.ocr_status,
        "preview_status": version.preview_status,
    }
