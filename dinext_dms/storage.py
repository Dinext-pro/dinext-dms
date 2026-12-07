"""Store revision content independently of Frappe's web-accessible File paths."""

import hashlib
import os
import re
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile

import frappe
from frappe import _
from document_management.frappe_document_management.utils import file_crypto
from document_management.frappe_document_management.utils.document_provider import provider_write
from frappe.core.api.file import get_max_file_size
from frappe.utils import nowdate

from dinext_dms import constants as c
from dinext_dms.versions import allow_version_insert, attachment_url, version_fields, version_filters

_KINDS = ("original", "preview")
MAX_PREVIEW_SIZE = 100 * 1024 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _blob_path(version_name, kind, checksum):
    if (
        kind not in _KINDS
        or not isinstance(version_name, str)
        or not version_name
        or not isinstance(checksum, str)
        or not _DIGEST.fullmatch(checksum)
    ):
        raise frappe.ValidationError(_("Invalid document content identity."))
    identifier = hashlib.sha256(version_name.encode()).hexdigest()
    return Path(frappe.get_site_path("private", "dinext_dms", identifier, f"{kind}-{checksum}"))


def _raw_checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_blob(version_name, kind, checksum, *, expected_size=None):
    content, _encrypted = read_verified_blob(version_name, kind, checksum, expected_size=expected_size)
    return content


def read_verified_blob(version_name, kind, checksum, *, expected_size=None):
    """Check sealed size and digest independently of the current upload limit."""
    path = _blob_path(version_name, kind, checksum)
    if kind == "original" and expected_size is None:
        expected_size = frappe.db.get_value(
            c.VERSION, version_filters(name=version_name, **{c.VERSION_SHA256: checksum}), "file_size"
        )
    limit = expected_size if expected_size is not None else (
        get_max_file_size() if kind == "original" else MAX_PREVIEW_SIZE
    )
    if limit <= 0:
        raise frappe.ValidationError(_("Document content failed its integrity check."))
    try:
        with path.open("rb") as stream:
            magic = stream.read(len(file_crypto.MAGIC))
            stream.seek(0)
            encoded = magic in (file_crypto.MAGIC, file_crypto.LEGACY_MAGIC)
            if encoded and os.fstat(stream.fileno()).st_size <= limit:
                # Earlier cleartext uploads could begin with either native encryption marker.
                encoded = hashlib.file_digest(stream, "sha256").hexdigest() != checksum
                stream.seek(0)
            if encoded:
                with BytesIO() as clear:
                    for block in file_crypto.iter_decrypted_stream(stream):
                        if clear.tell() + len(block) > limit:
                            raise frappe.ValidationError(_("Document content failed its integrity check."))
                        clear.write(block)
                    content = clear.getvalue()
            else:
                content = stream.read(limit + 1)
    except FileNotFoundError as exc:
        raise frappe.DoesNotExistError(_("Document content is unavailable.")) from exc
    if (
        len(content) > limit or (expected_size is not None and len(content) != expected_size)
        or hashlib.sha256(content).hexdigest() != checksum
    ):
        raise frappe.ValidationError(_("Document content failed its integrity check."))
    return content, encoded


def write_blob(version_name, kind, content):
    limit = get_max_file_size() if kind == "original" else MAX_PREVIEW_SIZE
    if kind not in _KINDS or not isinstance(content, bytes) or not 0 < len(content) <= limit:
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
        file_crypto.encrypt_path_at_rest(temporary_path, known_plaintext=True)
        try:
            os.link(temporary_path, path)
        except FileExistsError:
            read_blob(version_name, kind, checksum, expected_size=len(content))
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return checksum


def remove_blob(version_name, kind, checksum):
    """Remove a newly created blob after its owning transaction rolls back."""
    _blob_path(version_name, kind, checksum).unlink(missing_ok=True)


def version_for(document, version_name, *, for_update=False):
    if not document or not version_name:
        raise frappe.DoesNotExistError(_("Document version is unavailable."))
    version = frappe.db.get_value(
        c.VERSION,
        version_filters(document, name=version_name),
        version_fields(
            "name", "file_name", "file_checksum", "file_size", "original_id", "preview_checksum",
            "preview_status", "ocr_status", "ocr_content",
        ),
        as_dict=True,
        for_update=for_update,
    )
    if not version:
        raise frappe.DoesNotExistError(_("Document version is unavailable."))
    return version


def append_version(document, filename, content):
    if document.is_new():
        with provider_write(c.PROVIDER):
            # Keep the name already assigned for the automatic document number.
            document.insert(ignore_permissions=True, set_name=document.name)

    checksum = hashlib.sha256(content).hexdigest()
    # Ingestion locks and loads the parent before appending. Its child rows
    # include files added by the transaction that last held that lock.
    stored = document.get(c.VERSIONS_FIELD) or ()
    for row in stored:
        if row.get(c.VERSION_SHA256) == checksum:
            version = version_for(document.name, row.name, for_update=True)
            read_blob(version.name, "original", version.file_checksum, expected_size=version.file_size)
            return version

    name = frappe.generate_hash(length=24)
    version = document.append(c.VERSIONS_FIELD, {
        c.VERSION_FILE_NAME: filename,
        c.VERSION_SHA256: checksum,
        "attachment": attachment_url(name, "original"),
        "version_number": str(len(stored) + 1),
        "release_date": nowdate(),
        "file_size": len(content),
        "ocr_status": "Pending",
        "preview_status": "Pending",
    })
    with allow_version_insert():
        version.insert(ignore_permissions=True, set_name=name)
    write_blob(version.name, "original", content)
    # Each fresh version has its own identity, including when two documents share the same bytes.
    frappe.db.after_rollback.add(lambda: remove_blob(version.name, "original", checksum))
    return version_for(document.name, version.name)


def version_content(document, version_name):
    version = version_for(document, version_name)
    return {
        "checksum": version.file_checksum,
        "text": version.ocr_content or "",
        "ocr_status": version.ocr_status,
        "preview_status": version.preview_status,
    }
