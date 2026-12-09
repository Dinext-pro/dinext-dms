"""Build a private PDF preview and search text from the exact stored original."""

import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import frappe
from document_management.frappe_document_management.utils import ocr_worker
from frappe import _
from frappe.utils import get_datetime, now_datetime

from dinext_dms import constants as c
from dinext_dms.preview_handlers import handler_for
from dinext_dms.storage import read_blob, version_for, write_blob
from dinext_dms.versions import attachment_url, version_fields, version_filters

_OFFICE = {".docx", ".xlsx", ".pptx"}
_IMAGES = {".png", ".jpg", ".jpeg", ".tif", ".tiff"}
_OFFICE_TIMEOUT = 180
_FAILURE = {"ocr_status": "Failed", "preview_status": "Failed"}


def _job_fields(document, version_name):
    values = frappe.db.get_value(
        c.VERSION,
        version_filters(document, name=version_name),
        ["ocr_status", "ocr_started_at", "ocr_lease_token", "preview_checksum"],
        for_update=True,
        as_dict=True,
    )
    if not values:
        raise frappe.DoesNotExistError(_("Document version is unavailable."))
    return values


def _job_timeout():
    # Office conversion and local OCR can run successively in the same worker.
    return _OFFICE_TIMEOUT + 60 * ocr_worker._ocr_timeout_minutes()


def _lease_cutoff():
    return now_datetime() - timedelta(seconds=_job_timeout() + 60)


def _active(values):
    return (
        values.ocr_status == "Processing"
        and values.ocr_started_at
        and get_datetime(values.ocr_started_at) >= _lease_cutoff()
    )


def enqueue_processing(document, version_name, *, retry=False):
    values = _job_fields(document, version_name)
    if _active(values):
        if retry:
            frappe.throw(_("OCR is already processing this version."))
        return
    if retry:
        frappe.db.set_value(
            c.VERSION,
            version_filters(document, name=version_name),
            {"ocr_status": "Pending", "preview_status": "Completed" if values.preview_checksum else "Pending",
             "ocr_lease_token": None, "ocr_started_at": None},
        )
    elif values.ocr_status == "Completed":
        return
    frappe.enqueue(
        process_version,
        queue=frappe.conf.get("dinext_dms_ocr_queue") or "long",
        timeout=_job_timeout(),
        enqueue_after_commit=True,
        document=document,
        version_name=version_name,
    )


def _recognize_pdf(pdf, extension, directory):
    config = ocr_worker._ocr_config()
    pages = ocr_worker._extract_pdf_pages(pdf)
    needs_ocr = extension in _IMAGES or ocr_worker._pdf_needs_ocr(pages, config.min_text_chars)
    if ocr_worker._should_run_local_ocr(config, needs_ocr):
        result, output, recognized_pages = ocr_worker._run_local_ocr(
            str(pdf), "pdf", directory, config,
            timeout_seconds=max(60, 60 * ocr_worker._ocr_timeout_minutes() - 30),
        )
        result.check_returncode()
        if not Path(output).is_file():
            raise RuntimeError("OCR produced no PDF")
        if any(page.strip() for page in recognized_pages):
            pages = recognized_pages
        elif not any(page.strip() for page in pages):
            raise RuntimeError("OCR produced no text")
        if ocr_worker._should_store_archive(config, "pdf", needs_ocr, True):
            pdf = Path(output)
    return "\f".join(pages)[:2_000_000], pdf


def _process_original(file_name, content):
    extension = Path(file_name).suffix.lower()
    if extension == ".txt":
        return content.decode("utf-8")[:2_000_000], None
    if handler := handler_for(extension):
        if handler.mode == "inline":
            return "", None
        preview = handler.convert(content)
        if not isinstance(preview, bytes) or not preview.startswith(b"%PDF-"):
            raise ValueError("The preview handler returned an invalid PDF")
        return "", preview

    with TemporaryDirectory(prefix="dinext-dms-") as directory:
        scratch = Path(directory)
        source = scratch / f"original{extension}"
        source.write_bytes(content)
        pdf = source
        if extension in _OFFICE:
            executable = (
                frappe.conf.get("dinext_dms_libreoffice")
                or frappe.conf.get("document_management_libreoffice")
                or shutil.which("libreoffice")
            )
            if not executable:
                raise RuntimeError("LibreOffice is required for Office previews")
            subprocess.run(
                [executable, f"-env:UserInstallation={(scratch / 'profile').as_uri()}",
                 "--headless", "--convert-to", "pdf", "--outdir", directory, str(source)],
                check=True, capture_output=True, timeout=_OFFICE_TIMEOUT,
            )
            pdf = source.with_suffix(".pdf")
        elif extension in _IMAGES:
            from PIL import Image, ImageSequence

            with Image.open(source) as image:
                pages = [frame.convert("RGB") for frame in ImageSequence.Iterator(image)]
            pdf = source.with_suffix(".pdf")
            pages[0].save(pdf, save_all=True, append_images=pages[1:])
        elif extension != ".pdf":
            raise ValueError("Unsupported document format")

        text, pdf = _recognize_pdf(pdf, extension, directory)
        if pdf == source:
            return text, None
        with pdf.open("rb") as stream:
            return text, stream.read(100 * 1024 * 1024 + 1)


def process_version(document, version_name):
    from dinext_dms.search import index_processed_version
    from dinext_dms.tagging import enqueue_effective_tags

    try:
        values = _job_fields(document, version_name)
    except frappe.DoesNotExistError:
        return
    if values.ocr_status == "Completed" or _active(values):
        return
    lease = frappe.generate_hash(length=24)
    frappe.db.set_value(
        c.VERSION, version_filters(document, name=version_name),
        {"ocr_status": "Processing", "ocr_started_at": now_datetime(), "ocr_lease_token": lease},
    )
    frappe.db.commit()
    preview = None
    try:
        version = version_for(document, version_name)
        content = read_blob(version.name, "original", version.file_checksum, expected_size=version.file_size)
        text, preview = _process_original(version.file_name, content)
        result = {
            "ocr_status": "Completed",
            "ocr_content": text,
            "preview_status": "Completed",
        }
    except (OSError, RuntimeError, ValueError, frappe.ValidationError, frappe.DoesNotExistError, subprocess.SubprocessError):
        frappe.logger("dinext_dms").warning("Processing failed for document version %s", version_name, exc_info=True)
        result = dict(_FAILURE)
    try:
        current = _job_fields(document, version_name)
    except frappe.DoesNotExistError:
        return
    if current.ocr_lease_token != lease:
        return
    if result["ocr_status"] == "Completed":
        try:
            result["preview_checksum"] = (
                write_blob(version_name, "preview", preview) if preview is not None else current.preview_checksum
            )
            if result["preview_checksum"] or version.file_name.lower().endswith(".pdf"):
                result["preview_attachment"] = attachment_url(version_name, "preview")
        except (OSError, frappe.ValidationError):
            frappe.logger("dinext_dms").warning("Could not write preview for version %s", version_name, exc_info=True)
            result = dict(_FAILURE)
    frappe.db.set_value(
        c.VERSION, version_filters(document, name=version_name),
        {**result, "ocr_lease_token": None, "ocr_started_at": None},
    )
    if result["ocr_status"] == "Completed":
        enqueue_effective_tags(document, version=version_name)
    frappe.db.commit()
    if result["ocr_status"] == "Completed":
        index_processed_version(document, version_name)


def recover_stale_versions():
    """Requeue interrupted managed OCR after its lease expires."""
    recovered = []
    for version in frappe.get_all(
        c.VERSION,
        filters=version_filters(ocr_status="Processing"),
        or_filters=[
            [c.VERSION, "ocr_started_at", "<", _lease_cutoff()],
            [c.VERSION, "ocr_started_at", "is", "not set"],
        ],
        fields=version_fields("name", "document"),
    ):
        state = _job_fields(version.document, version.name)
        if state.ocr_status == "Processing" and not _active(state):
            enqueue_processing(version.document, version.name, retry=True)
            recovered.append(version.name)
    return recovered
