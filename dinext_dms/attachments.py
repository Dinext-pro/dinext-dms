"""Select existing business attachments and register them in the managed archive."""

import hashlib
import re
from datetime import date, datetime, time
from pathlib import PurePath
from urllib.parse import quote

import frappe
from dinext_dms import is_enabled
from frappe import _
from frappe.core.api.file import get_max_file_size
from frappe.core.doctype.file.file import has_permission
from frappe.utils.file_manager import get_content_hash
from pypika.enums import Order
from pypika.functions import Lower
from werkzeug.wrappers import Response

from dinext_dms import catalog
from dinext_dms import constants as c
from dinext_dms.access import can_import_attachments, check_target, document_allowed, revision_allowed
from dinext_dms.approvals import draft_lifecycle_actions
from dinext_dms.attachment_sources import (
    find_registration,
    local_attachment,
    read_local_attachment,
    source_evidence,
    source_key,
)
from dinext_dms.identity import fingerprint
from dinext_dms.ingestion import ingest, validate_upload
from dinext_dms.link_rules import can_link_target, link_doctypes_allowed
from dinext_dms.models import (
    AttachmentCandidate,
    AttachmentCandidatesFormInput,
    AttachmentCandidatesResponse,
    AttachmentFilterOption,
    AttachmentOptionsFormInput,
    AttachmentOptionsResponse,
    AttachmentRegistration,
    AttachmentSelectionFormInput,
    RegisterAttachmentsFormInput,
    RegisterAttachmentsResponse,
    RegisteredAttachment,
)
from dinext_dms.preview_handlers import allowed_upload_extensions
from dinext_dms.revisions import is_published_revision, submit_revision
from dinext_dms.scope_access import Access, category_level
from dinext_dms.target_records import target_creation, target_meta

_PAGE_SIZE = 25
_BATCH_LIMIT = 25
_SCAN_SIZE = 100
_BASE_FILTERS = {"search", "record", "from_date", "to_date", "format"}
_LINK_FILTERS = {"project": "Project", "company": "Company", "customer": "Customer", "supplier": "Supplier"}


class AttachmentError(frappe.ValidationError):
    pass


def _formats():
    return {extension[1:] for extension in allowed_upload_extensions()}


def _require_registrar():
    if not is_enabled() or not can_import_attachments(frappe.session.user):
        raise frappe.PermissionError(_("You cannot register existing attachments."))


def _source_filters(doctype) -> list[AttachmentFilterOption]:
    meta = target_meta(doctype)
    if not meta:
        raise frappe.ValidationError(_("Choose an installed source document type."))
    if not link_doctypes_allowed(doctype):
        frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
    if meta.issingle or meta.is_virtual:
        return []
    fields = []
    for key, link_doctype in _LINK_FILTERS.items():
        field = meta.get_field(key)
        if key == "project" and doctype == "Project":
            fields.append({"key": key, "label": _("Project"), "options": link_doctype})
        elif field and not field.permlevel and field.fieldtype == "Link" and field.options == link_doctype:
            fields.append({"key": key, "label": _(field.label), "options": link_doctype})
    return fields


@frappe.whitelist(methods=["GET"])
def options(source_doctype=None) -> AttachmentOptionsResponse:
    """Return permitted attachment filters and registration settings."""
    form_input: AttachmentOptionsFormInput = {"source_doctype": source_doctype}
    _require_registrar()
    available = catalog.options()
    source_doctype = form_input.get("source_doctype")
    return {
        "extra_filters": _source_filters(source_doctype) if source_doctype else [],
        "companies": available["companies"],
        "categories": [row["name"] for row in available["categories"] if row["can_write_documents"]],
        "formats": sorted(_formats()),
        "batch_limit": _BATCH_LIMIT,
    }


def _parse_filters(value, extra):
    try:
        filters = frappe.parse_json(value) if value else {}
    except ValueError:
        filters = None
    if not isinstance(filters, dict) or any(
        key not in _BASE_FILTERS | extra or not isinstance(content, str) or len(content) > 140
        for key, content in filters.items()
    ):
        raise frappe.ValidationError(_("Use the filters available for this source document type."))
    return {key: content.strip() for key, content in filters.items() if content.strip()}


def _attachment_query(doctype, filters, extra):
    file = frappe.qb.DocType("File")
    query = (
        frappe.qb.from_(file)
        .select(file.name)
        .where(file.attached_to_doctype == doctype)
        .where(file.is_folder == 0)
        .where(
            ((file.is_private == 1) & file.file_url.like("/private/files/%"))
            | ((file.is_private == 0) & file.file_url.like("/files/%"))
        )
    )
    if name := filters.get("record"):
        query = query.where(file.attached_to_name == name)
    if pattern := filters.get("search"):
        escaped = pattern.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(file.file_name.like(f"%{escaped}%"))
    if extension := filters.get("format"):
        if extension not in _formats():
            raise frappe.ValidationError(_("Choose an available file format."))
        query = query.where(Lower(file.file_name).like(f"%.{extension}"))
    try:
        start = date.fromisoformat(filters["from_date"]) if "from_date" in filters else None
        end = date.fromisoformat(filters["to_date"]) if "to_date" in filters else None
        if start and end and start > end:
            raise ValueError
    except ValueError:
        raise frappe.ValidationError(_("Choose a valid range of attachment dates."))
    if start:
        query = query.where(file.creation >= datetime.combine(start, time.min))
    if end:
        query = query.where(file.creation <= datetime.combine(end, time.max))
    related = {key: value for key, value in filters.items() if key in extra}
    if doctype == "Project" and "project" in related:
        query = query.where(file.attached_to_name == related.pop("project"))
    if related:
        source = frappe.qb.DocType(doctype)
        query = query.join(source).on(file.attached_to_name == source.name)
        for key, value in related.items():
            query = query.where(source[key] == value)
    return query.orderby(file.creation, file.name, order=Order.desc)


def _selection(file, target):
    return fingerprint(
        [
            source_key(file),
            file.file_name,
            file.file_url,
            file.is_private,
            file.file_size,
            file.content_hash,
            str(file.modified),
            target.doctype,
            target.name,
            str(target_creation(target)),
        ]
    )


def _readable_target(file, user):
    if local_attachment(file) and has_permission(file, "read", user=user):
        return check_target(file.attached_to_doctype, file.attached_to_name, user=user)
    return None


def _source(file, selection, *, for_update=False):
    if for_update:
        # Lock the File before any consistent read creates a MariaDB REPEATABLE READ snapshot.
        record = frappe.qb.DocType("File")
        frappe.qb.from_(record).select(record.name).where(record.name == file).for_update().run()
    try:
        source = frappe.get_doc("File", file)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        raise frappe.PermissionError(_("You can no longer access this attachment.")) from None
    target = _readable_target(source, frappe.session.user)
    if not target:
        raise frappe.PermissionError(_("You can no longer access this attachment."))
    if selection != _selection(source, target):
        raise AttachmentError(_("The attachment changed. Refresh the list and select it again."))
    return source, target


def _visible_registration(mapping, user):
    if not mapping:
        return {}
    try:
        parent = frappe.get_doc(c.DOCUMENT, mapping.document)
        revision = frappe.get_doc(c.REVISION, mapping.name)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return {}
    if document_allowed(parent, user) and revision_allowed(revision, user, parent=parent):
        return {"document": parent.name, "revision": revision.name}
    return {}


@frappe.whitelist(methods=["GET"])
def candidates(source_doctype, filters=None, start=0) -> AttachmentCandidatesResponse:
    """List one page of attachments the user can read."""
    form_input: AttachmentCandidatesFormInput = {
        "source_doctype": source_doctype, "filters": filters, "start": start,
    }
    _require_registrar()
    source_doctype = form_input["source_doctype"]
    extra = {row["key"] for row in _source_filters(source_doctype)}
    query = _attachment_query(source_doctype, _parse_filters(form_input.get("filters"), extra), extra)
    try:
        start = int(form_input.get("start", 0))
        if start < 0 or start > 2**31 - 1:
            raise ValueError
    except (TypeError, ValueError):
        raise frappe.ValidationError(_("Invalid attachment page."))

    user = frappe.session.user
    items: list[AttachmentCandidate] = []
    formats = _formats()
    scanned = 0
    visible = 0
    while names := query.offset(scanned).limit(_SCAN_SIZE).run(pluck=True):
        for name in names:
            file = frappe.get_doc("File", name)
            target = _readable_target(file, user)
            if not target:
                continue
            visible += 1
            if visible <= start:
                continue
            if len(items) == _PAGE_SIZE:
                return {"items": items, "next": start + _PAGE_SIZE}

            fmt = PurePath(file.file_name).suffix.lower()[1:]
            mapping = find_registration(file)
            supported = fmt in formats and (file.file_size is None or 0 < file.file_size <= get_max_file_size())
            items.append(
                {
                    "file": name,
                    "filename": file.file_name,
                    "added_at": file.creation,
                    "source_doctype": source_doctype,
                    "source_name": target.name,
                    "format": fmt,
                    "state": "registered" if mapping else ("available" if supported else "unsupported"),
                    "selection": _selection(file, target) if supported else None,
                    "can_select": supported
                    and not mapping
                    and can_link_target(target, user),
                    "preview_inline": supported and fmt in c.INLINE_PREVIEW_TYPES,
                    **_visible_registration(mapping, user),
                }
            )
        if len(names) < _SCAN_SIZE:
            break
        scanned += _SCAN_SIZE
    return {"items": items, "next": None}


def _read_source(file):
    try:
        content = read_local_attachment(file)
        filename = validate_upload(file.file_name, content)
    except OSError:
        raise AttachmentError(_("The original attachment could not be read.")) from None
    except frappe.ValidationError as error:
        raise AttachmentError(str(error)) from None
    if file.content_hash and file.content_hash != get_content_hash(content):
        raise AttachmentError(_("The attachment contents no longer match the source File."))
    return filename, content


def _valid_entry(entry):
    return (
        isinstance(entry, dict)
        and set(entry) == {"file", "selection"}
        and isinstance(entry["file"], str)
        and 0 < len(entry["file"]) <= 140
        and isinstance(entry["selection"], str)
        and re.fullmatch(r"[a-f0-9]{64}", entry["selection"])
    )


@frappe.whitelist(methods=["GET"])
def preview(file, selection) -> Response:
    """Stream the selected attachment if its contents and permissions still match."""
    form_input: AttachmentSelectionFormInput = {"file": file, "selection": selection}
    _require_registrar()
    if not _valid_entry(form_input):
        raise frappe.ValidationError(_("Choose an attachment from the list."))
    source, _target = _source(**form_input)
    filename, content = _read_source(source)
    extension = PurePath(filename).suffix.lower()[1:]
    inline = c.INLINE_PREVIEW_TYPES.get(extension)
    response = Response(content, content_type=inline or "application/octet-stream")
    disposition = "inline" if inline else "attachment"
    response.headers["Content-Disposition"] = (
        f"{disposition}; filename=attachment.{extension}; filename*=UTF-8''{quote(filename, safe='')}"
    )
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "sandbox"
    return response


def _register_one(source_doctype, entry, company, category) -> AttachmentRegistration:
    user = frappe.session.user
    if category_level(category, user) < Access.FULL:
        raise frappe.PermissionError(_("Choose a company and category you can register in."))
    source, target = _source(entry["file"], entry["selection"], for_update=True)
    if target.doctype != source_doctype:
        raise frappe.PermissionError(_("You can no longer register this attachment."))

    mapping = find_registration(source)
    if mapping:
        return {
            "status": "skipped",
            "message": _("This attachment is already registered."),
            **_visible_registration(mapping, user),
        }

    if not can_link_target(target, user):
        raise frappe.PermissionError(_("You can no longer register this attachment."))
    filename, content = _read_source(source)
    from dinext_dms.file_access import protect_original

    protect_original(source)
    request_id = f"attachment-{source_key(source)}"
    title = PurePath(filename).stem.translate(str.maketrans("<>", "‹›"))[:140].strip() or filename[:140]
    draft = ingest(
        filename=filename,
        content=content,
        operation_id=request_id,
        title=title,
        company=company,
        category=category,
        primary_doctype=target.doctype,
        primary_name=target.name,
        source_evidence=source_evidence(source, hashlib.sha256(content).hexdigest()),
        source_attachment_key=source_key(source),
    )
    parent = frappe.get_doc(c.DOCUMENT, draft.document, for_update=True)
    revision = draft
    if draft_lifecycle_actions(parent, draft)["can_submit"]:
        revision = submit_revision(draft.name, request_id)
    published = is_published_revision(revision)
    return {
        "status": "added",
        "message": _("Revision submitted.") if published else _("Working revision created."),
        "document": revision.document,
        "revision": revision.name,
    }


def _commit_attachment(source_doctype, entry, company, category):
    for attempt in range(3):
        # Each try needs a fresh snapshot and full rollback callbacks for managed file storage.
        frappe.db.rollback()
        try:
            result = _register_one(source_doctype, entry, company, category)
            frappe.db.commit()
            return result
        except frappe.QueryDeadlockError:
            if attempt == 2:
                raise


@frappe.whitelist(methods=["POST"])
def register_selected(source_doctype, entries, company, category) -> RegisterAttachmentsResponse:
    """Register the selected attachments and report the outcome for each File."""
    form_input: RegisterAttachmentsFormInput = {
        "source_doctype": source_doctype, "entries": entries, "company": company, "category": category,
    }
    available = options()
    source_doctype, company, category = form_input["source_doctype"], form_input["company"], form_input["category"]
    if not target_meta(source_doctype):
        raise frappe.ValidationError(_("Choose an installed source document type."))
    if company not in available["companies"] or category not in available["categories"]:
        raise frappe.PermissionError(_("Choose a company and category you can register in."))
    try:
        entries = frappe.parse_json(form_input["entries"])
    except ValueError:
        entries = None
    if (
        not isinstance(entries, list)
        or not 1 <= len(entries) <= _BATCH_LIMIT
        or not all(_valid_entry(entry) for entry in entries)
        or len({entry["file"] for entry in entries}) != len(entries)
    ):
        raise frappe.ValidationError(
            _("Select between 1 and {0} different attachments.").format(_BATCH_LIMIT)
        )

    items: list[RegisteredAttachment] = []
    for entry in entries:
        result: AttachmentRegistration
        try:
            result = _commit_attachment(source_doctype, entry, company, category)
        except (frappe.PermissionError, frappe.DoesNotExistError):
            frappe.db.rollback()
            result = {"status": "error", "message": _("You can no longer register this attachment.")}
        except AttachmentError as error:
            frappe.db.rollback()
            result = {"status": "error", "message": str(error)}
        except frappe.ValidationError:
            frappe.db.rollback()
            result = {"status": "error", "message": _("Check the file and attachment registration settings.")}
        except Exception:
            frappe.db.rollback()
            frappe.logger("dinext_dms").exception("Attachment registration failed")
            result = {"status": "error", "message": _("Registration could not be completed. Try again.")}
        frappe.clear_messages()
        items.append({"file": entry["file"], **result})
    return {"items": items}
