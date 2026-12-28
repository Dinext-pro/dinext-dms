"""Store a private original and create its working revision in one request."""

import hashlib
import re
from io import BytesIO
from pathlib import PurePath
from zipfile import BadZipFile, ZipFile

import frappe
from frappe import _
from frappe.utils import cint
from frappe.core.api.file import get_max_file_size

from dinext_dms import constants as c
from dinext_dms.access import require_document, require_revision, revision_allowed, target_company, visible_primary_context
from dinext_dms.identity import canonical_json, fingerprint, operation_key
from dinext_dms.link_rules import check_link_target
from dinext_dms.preview_handlers import BUILTIN_EXTENSIONS, handler_for
from dinext_dms.processing import enqueue_processing
from dinext_dms.revisions import allow_revision_write, read_original, snapshot, update_draft_requests
from dinext_dms.storage import append_version
from dinext_dms.target_records import target_creation

_SIGNATURES = {
    ".pdf": (b"%PDF-",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".tif": (b"II*\x00", b"MM\x00*"),
    ".tiff": (b"II*\x00", b"MM\x00*"),
}
_OFFICE_ROOT = {".docx": "word/", ".xlsx": "xl/", ".pptx": "ppt/"}


def validated_operation(operation, request_id):
    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9A-Za-z_-]{8,128}", request_id):
        frappe.throw(_("A valid request ID is required."))
    return operation_key(frappe.session.user, operation, request_id)


def validate_upload(filename, content):
    filename = PurePath(str(filename or "").replace("\\", "/")).name.strip()
    extension = PurePath(filename).suffix.lower()
    handler = handler_for(extension)
    if (
        not filename
        or len(filename) > 180
        or any(ord(char) < 32 for char in filename)
        or (extension not in BUILTIN_EXTENSIONS and handler is None)
    ):
        frappe.throw(_("Choose one of the supported file formats."))
    limit = get_max_file_size()
    if not content or len(content) > limit:
        frappe.throw(_("The original must be between 1 byte and {0} bytes.").format(limit))
    if handler:
        handler.validate(content)
    if extension in _SIGNATURES and not content.startswith(_SIGNATURES[extension]):
        frappe.throw(_("The content does not match the file extension."))
    if extension in _OFFICE_ROOT:
        _validate_office_archive(content, _OFFICE_ROOT[extension])
    elif extension == ".txt":
        try:
            content.decode("utf-8")
        except UnicodeError:
            frappe.throw(_("Use UTF-8 for plain text documents."))
        if b"\x00" in content:
            frappe.throw(_("Use UTF-8 for plain text documents."))
    return filename


def _validate_office_archive(content, folder):
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            names = {entry.filename for entry in entries}
            if (
                "[Content_Types].xml" not in names
                or not any(name.startswith(folder) for name in names)
                or len(entries) > 5000
                or sum(e.file_size for e in entries) > 100 * 1024 * 1024
                or any(e.flag_bits & 1 or e.filename.lower().endswith("vbaproject.bin") for e in entries)
            ):
                frappe.throw(_("The Office document package is unsupported."))
    except BadZipFile:
        frappe.throw(_("The content does not match the file extension."))


def _plain_text(text, label, *, required=False):
    text = (text or "").strip()
    if (required and not text) or len(text) > 140 or any(ord(c_) < 32 or c_ in "<>" for c_ in text):
        frappe.throw(_("{0} must contain valid text up to 140 characters.").format(_(label)))
    return text


def resolve_destination(
    *, title, document, company, category, primary_doctype, primary_name, allow_working=False
):
    if document:
        parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
        require_document(parent, "edit")
        if (
            (primary_doctype or primary_name) and parent.get(c.TARGET_DOCTYPE)
            and not visible_primary_context(parent, frappe.session.user)
        ):
            frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
        if any(
            value and value != current
            for value, current in (
                (company, parent.get(c.COMPANY)),
                (category, parent.category),
                (primary_doctype, parent.get(c.TARGET_DOCTYPE)),
                (primary_name, parent.get(c.TARGET_NAME)),
            )
        ):
            frappe.throw(_("Use the existing company, category and context for a new revision."))
        if parent.get(c.WORKING) and not allow_working:
            frappe.throw(_("Finish or discard the working revision before creating another."))
    else:
        if bool(primary_doctype) != bool(primary_name):
            frappe.throw(_("Select a complete primary context."))
        target = None
        if primary_doctype:
            target = check_link_target(primary_doctype, primary_name, user=frappe.session.user)
            if not target or target_company(target) not in (None, company):
                frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
        parent = frappe.new_doc(c.DOCUMENT).update(
            {
                "title": title,
                "status": c.DRAFT,
                "category": category,
                c.OWNER_FIELD: c.PROVIDER,
                c.COMPANY: company,
                c.TARGET_DOCTYPE: primary_doctype,
                c.TARGET_NAME: primary_name,
                c.TARGET_CREATION: target_creation(target) if target else None,
            }
        )
        require_document(parent, "create")
    return parent


def ingest(
    *,
    filename=None,
    content=None,
    operation_id,
    title,
    document_number=None,
    document=None,
    company=None,
    category=None,
    management_mode=None,
    primary_doctype=None,
    primary_name=None,
    source_evidence=None,
    source_attachment_key=None,
    import_fingerprint=None,
    field_values=None,
    carry_ocr=False,
    ocr_source_revision=None,
    existing_original=None,
    workflow_requests=None,
):
    from dinext_dms.document_fields import inserted_snapshot, prepare_ingest

    actor = frappe.session.user
    if field_values is not None:
        field_values = frappe.parse_json(field_values)
    key = validated_operation("ingest", operation_id)
    if existing_original is not None:
        if existing_original.document != document:
            frappe.throw(_("The original does not match this revision."))
        require_revision(existing_original)
        filename, content = read_original(existing_original)
    else:
        filename = validate_upload(filename, content)
    title = _plain_text(title, "Title", required=True)
    number = _plain_text(document_number, "Document Number")
    original_hash = hashlib.sha256(content).hexdigest()
    details = [
        document,
        company,
        category,
        None,
        primary_doctype,
        primary_name,
        filename,
        original_hash,
        title,
        number,
        source_evidence,
    ]
    if source_attachment_key:
        details.append(source_attachment_key)
    if import_fingerprint:
        details.append({"import": import_fingerprint})
    entered_fields = field_values
    if import_fingerprint and isinstance(field_values, dict):
        # Parent dates initialize the destination, as they did in older ZIP imports.
        entered_fields = {key: value for key, value in field_values.items() if key not in {"review_date", "expiry_date"}}
    if entered_fields:
        details.append({"fields": entered_fields})
    if workflow_requests:
        details.append({"workflow_requests": workflow_requests})
    original_parameters = fingerprint(details)
    parameters = (
        fingerprint([*details, {"ocr_source_revision": ocr_source_revision}])
        if ocr_source_revision else original_parameters
    )
    # Serialize retransmissions before allocating a second Document or blob.
    frappe.db.get_value("User", actor, "name", for_update=True)
    duplicate = frappe.db.get_value(c.REVISION, {"ingest_key": key}, "name", for_update=True)
    if duplicate:
        previous = frappe.get_doc(c.REVISION, duplicate)
        require_document(frappe.get_doc(c.DOCUMENT, previous.document), "edit" if document else "create")
        require_revision(previous)
        # Pre-cutover requests included mode in this slot. Match historical retries without
        # accepting changed content, destination or metadata.
        legacy_details = details.copy()
        legacy_details[3] = previous.get("management_mode")
        if previous.ingest_fingerprint not in {parameters, original_parameters, fingerprint(legacy_details)}:
            frappe.throw(_("This request ID was already used for different document details."))
        return previous

    parent = resolve_destination(
        title=title, document=document, company=company, category=category,
        primary_doctype=primary_doctype, primary_name=primary_name,
    )
    number, fields = prepare_ingest(
        parent, title, number, field_values, original_sha256=original_hash,
        carry_ocr=carry_ocr, ocr_source_revision=ocr_source_revision, importing=bool(import_fingerprint),
    )
    first_revision = parent.is_new()
    version = append_version(parent, filename, content)
    if first_revision:
        fields = inserted_snapshot(parent, fields)
    metadata = snapshot(parent, title=title, number=number, original_sha256=original_hash, fields=fields)
    previous = frappe.get_all(
        c.REVISION,
        filters={"document": parent.name},
        fields=["name", "revision_number"],
        order_by="revision_number desc",
        limit=1,
    )
    predecessor = previous[0] if previous else None
    meta = frappe.get_meta(c.REVISION)
    requests = {key: cint(meta.get_field(key).default) for key in c.WORKFLOW_REQUEST_FIELDS}
    requests.update(workflow_requests or {})
    revision = frappe.get_doc(
        {
            "doctype": c.REVISION,
            "document": parent.name,
            "title": title,
            "document_number": number,
            "original_file": version.original_id,
            "source_version_id": version.name,
            "original_sha256": original_hash,
            "revision_number": predecessor.revision_number + 1 if predecessor else 1,
            "predecessor": predecessor.name if predecessor else None,
            "metadata_snapshot": canonical_json(metadata),
            "content_fingerprint": fingerprint(metadata),
            "category": parent.category,
            "company": parent.get(c.COMPANY),
            "primary_doctype": parent.get(c.TARGET_DOCTYPE),
            "primary_name": parent.get(c.TARGET_NAME),
            "primary_creation": parent.get(c.TARGET_CREATION),
            "workflow_state": c.DRAFT,
            c.REVIEW_REQUESTED: 0,
            c.ACK_REQUESTED: requests[c.ACK_REQUESTED],
            "ingest_key": key,
            "ingest_fingerprint": parameters,
            "source_evidence": source_evidence,
            "source_attachment_key": source_attachment_key,
        }
    )
    from dinext_dms.checklists import carry_forward
    from dinext_dms.revision_tags import carry_manual, migrate_document_tags
    from dinext_dms.tagging import enqueue_revision_tags

    source = existing_original or (predecessor.name if predecessor else None)
    source_record = None
    if source:
        source_record = frappe.get_doc(c.REVISION, source) if isinstance(source, str) else source
        if source_record.document == parent.name:
            carry_forward(revision, source_record)
    with allow_revision_write():
        revision.insert(ignore_permissions=True)
    if source_record and source_record.document == parent.name and revision_allowed(source_record, actor, parent=parent):
        carry_manual(revision.name, source_record.name)
    elif not predecessor:
        migrate_document_tags(parent.name)
    frappe.db.set_value(c.DOCUMENT, parent.name, c.WORKING, revision.name)
    if requests[c.REVIEW_REQUESTED]:
        # The engine prepares the first round once the revision is the working edition.
        update_draft_requests(revision, {c.REVIEW_REQUESTED: requests[c.REVIEW_REQUESTED]})
        with allow_revision_write(mode="draft"):
            revision.save(ignore_permissions=True)
    enqueue_processing(parent.name, version.name)
    enqueue_revision_tags(parent.name, revision=revision.name)
    return revision
