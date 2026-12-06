"""Project authorized DMS links into Desk's existing attachment section."""

from pathlib import PurePath
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.core.doctype.file.file import has_permission as file_allowed
from frappe.desk.form.load import get_attachments
from frappe.model import get_permitted_fields

from document_management.frappe_document_management.utils.file_crypto import document_file_url
from dinext_dms import catalog, console, constants as c
from dinext_dms.access import (
    can_create_document,
    can_use_documents,
    catalog_target_reads,
    check_target,
    company_allowed,
    document_allowed,
    document_role_permission,
    require_primary_record_read,
    revision_allowed,
    target_company,
    target_permission,
)
from dinext_dms.attachment_sources import attached_document, find_registration, local_attachment
from dinext_dms.link_rules import can_link_target, check_link_target
from dinext_dms.models import (
    DeskAttachmentContext,
    DeskAttachmentFormInput,
    DeskAttachmentItem,
    ResolveFileFormInput,
    ResolveFileResponse,
)


def _scope_links(target):
    for row in catalog.target_references(target):
        yield row.document, row.revision
    for name in catalog.primary_documents(target):
        yield name, None


def validate_file_context(file, method=None):
    previous = file.get_doc_before_save()
    destination = (file.attached_to_doctype, file.attached_to_name)
    if not previous or not all(destination) or destination == (previous.attached_to_doctype, previous.attached_to_name):
        return
    documents = {document for document, _ in _file_documents(previous)}
    if not documents:
        return
    user = frappe.session.user
    target = check_link_target(*destination, user=user)
    if not target:
        frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
    company = target_company(target)
    if company and frappe.db.exists(c.DOCUMENT, {
        "name": ("in", tuple(documents)), c.OWNER_FIELD: c.PROVIDER, c.COMPANY: ("!=", company),
    }):
        frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)


def native_document_links(target, user, *, include_standalone=True):
    if include_standalone:
        for name in frappe.get_all(
            c.DOCUMENT, filters={"party_type": target.doctype, "party_name": target.name,
                                 c.OWNER_FIELD: ("is", "not set"), "is_deleted": 0}, pluck="name",
        ):
            yield name, None

    fields = [
        field for field in target.meta.fields
        if (field.fieldtype, field.options) in {("Link", c.DOCUMENT), ("Table", "Document Link")}
        or (field.fieldtype == "Dynamic Link" and target.get(field.options) == c.DOCUMENT)
    ]
    if not fields:
        return
    readable = get_permitted_fields(target.doctype, user=user, permission_type="read")
    for field in fields:
        if field.fieldtype == "Table" and not field.permlevel:
            yield from ((row.document, None) for row in (target.get(field.fieldname) or ()) if row.document)
        elif field.fieldname in readable and (field.fieldtype != "Dynamic Link" or field.options in readable):
            if isinstance(value := target.get(field.fieldname), str) and value:
                yield value, None


def _file_documents(file):
    if file.is_folder:
        return
    attachment = attached_document(file)
    if attachment and (file.attached_to_doctype != c.VERSION or attachment[1]):
        yield attachment

    if local_attachment(file) and (mapping := find_registration(file)):
        yield mapping.document, mapping.name
    yield from _scope_links(file)


def _file_links(file, user):
    if file_allowed(file, "read", user=user):
        yield from _file_documents(file)


def _get_file(name):
    try:
        return frappe.get_doc("File", name)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return None


def file_context_links(target, files, user):
    for row in files:
        file = _get_file(row.name)
        if file and (file.attached_to_doctype, file.attached_to_name) == (target.doctype, target.name):
            for document, revision in _file_links(file, user):
                yield file.name, document, revision


def _selected_revision(parent, pin, user):
    def visible(name):
        if not name:
            return None
        try:
            record = frappe.get_doc(c.REVISION, name)
        except frappe.DoesNotExistError:
            frappe.clear_last_message()
            return None
        if record.document == parent.name and revision_allowed(record, user, parent=parent):
            return record
        return None

    if pin:
        return visible(pin)
    preferred = (parent.get(c.EFFECTIVE), parent.get(c.WORKING))
    for name in preferred:
        if record := visible(name):
            return record
    for name in frappe.get_all(c.REVISION, filters={"document": parent.name}, pluck="name",
                               order_by="revision_number desc"):
        if name not in preferred and (record := visible(name)):
            return record
    return None


def _get_parent(name):
    if not name:
        return None
    try:
        return frappe.get_doc(c.DOCUMENT, name)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return None


def _project(parent, pin, user) -> DeskAttachmentItem | None:
    if not parent or parent.is_deleted:
        return None
    if parent.get(c.OWNER_FIELD) == c.PROVIDER:
        if not document_allowed(parent, user) or not (record := _selected_revision(parent, pin, user)):
            return None
        return {"document": parent.name, "revision": record.name, "title": record.title, "managed": True}
    if parent.get(c.OWNER_FIELD) or not parent.has_permission("read", user=user):
        return None
    versions = parent.get("versions") or ()
    selected = next((row for row in reversed(versions) if not pin or row.name == pin), None)
    if pin and not selected:
        return None
    return {"document": parent.name, "revision": selected.name if selected else None, "title": parent.title,
            "managed": False}


def _add_previews(entries, parents):
    managed = [{"name": item["revision"]} for item in entries if item["managed"]]
    console._add_file_metadata(managed)
    metadata = {row["name"]: row for row in managed}
    for item in entries:
        revision = item["revision"]
        if item["managed"]:
            row = metadata[revision]
            extension = PurePath(row.get("filename") or "").suffix.lstrip(".").lower()
            if row.get("preview_ready"):
                extension, representation = "pdf", "preview"
            elif extension in c.INLINE_PREVIEW_TYPES:
                representation = "inline"
            else:
                continue
            params = urlencode({"revision": revision, "representation": representation})
            item["preview"] = {"url": "/api/method/dinext_dms.api.read_revision?" + params, "format": extension}
        elif revision:
            parent = parents[item["document"]]
            version = next(row for row in parent.get("versions") if row.name == revision)
            extension = PurePath(version.attachment or "").suffix.lstrip(".").lower()
            if version.preview_attachment:
                extension, representation = "pdf", "Searchable PDF"
            elif extension in c.INLINE_PREVIEW_TYPES:
                representation = "Original"
            else:
                continue
            item["preview"] = {
                "url": document_file_url(parent.name, representation, version_name=revision), "format": extension,
            }


def _can_edit_document(parent, user):
    if parent.get(c.OWNER_FIELD) == c.PROVIDER:
        with require_primary_record_read():
            return document_allowed(parent, user, "edit")
    return not parent.get(c.OWNER_FIELD) and not parent.is_deleted and parent.has_permission("write", user=user)


def _can_detach_target(target, user):
    if not target_permission(target, user, "write"):
        return False
    if not target.meta.protect_attached_files or target.docstatus == 0:
        return True
    return target.docstatus == 2 and target_permission(target, user, "delete")


def _selected(target, files, user, *, include_detached=False):
    references = catalog.target_references(target, include_detached=True)
    detached = set() if include_detached else {
        row.document for row in references if row.relation == c.DETACHED_ATTACHMENT
    }
    entries, replacements, parents, projected = {}, {}, {}, {}
    has_related_documents = False

    def add(document, revision, *, related=False):
        nonlocal has_related_documents
        if not related and document in detached:
            return None
        if document not in parents:
            parents[document] = _get_parent(document)
        key = document, revision
        if key not in projected:
            projected[key] = _project(parents[document], revision, user)
        if not (item := projected[key]):
            return None
        if related and item["managed"]:
            parent = parents[document]
            selected = revision or parent.get(c.EFFECTIVE) or parent.get(c.WORKING)
            has_related_documents |= item["revision"] == selected
        if document not in detached:
            entries.setdefault(document, item)
            return item
        return None

    for row in references:
        if row.relation != c.DETACHED_ATTACHMENT:
            add(row.document, row.revision, related=True)
    for document in catalog.primary_documents(target):
        add(document, None, related=True)
    for document, revision in native_document_links(target, user):
        add(document, revision, related=True)
    for file, document, revision in file_context_links(target, files, user):
        if item := add(document, revision, related=True):
            replacements.setdefault(file, {"document": item["document"], "revision": item["revision"]})
    return entries, replacements, parents, has_related_documents


@catalog_target_reads()
def context(doctype, name, files) -> DeskAttachmentContext | None:
    user = frappe.session.user
    if not document_role_permission(user, "read") or not (target := check_target(doctype, name, user=user)):
        return None
    entries, replacements, parents, has_related_documents = _selected(target, files, user)
    has_related_documents = has_related_documents and can_use_documents(user)
    items = list(entries.values())
    detachable = bool(items) and _can_detach_target(target, user)
    for item in items:
        item["can_detach"] = bool(detachable and _can_edit_document(parents[item["document"]], user))
    _add_previews(items, parents)
    can_add = target_permission(target, user, "write") and can_link_target(target, user)
    can_attach = bool(can_add and document_role_permission(user, "write"))
    company = target_company(target)
    can_create = bool(can_add and can_create_document(user) and (not company or company_allowed(company, user)))
    if items or can_attach or can_create or has_related_documents:
        readable_company = target_company(target, disclose_to=user) if can_create and company else None
        return {"items": items, "files": replacements, "can_attach": can_attach, "can_create": can_create,
                "company": company if company == readable_company else None, "has_related_documents": has_related_documents}
    return None


@frappe.whitelist(methods=["GET"])
@catalog_target_reads()
def resolve_file(file: str) -> ResolveFileResponse | None:
    """Find the readable document and revision represented by a File."""
    form_input: ResolveFileFormInput = {"file": file}
    if not (source := _get_file(form_input["file"])):
        return None
    user = frappe.session.user
    if (
        source.attached_to_doctype and source.attached_to_name
        and source.attached_to_doctype not in {c.DOCUMENT, c.REVISION, c.VERSION, "Document Version"}
        and not check_target(source.attached_to_doctype, source.attached_to_name, user=user)
    ):
        return None
    for document, pin in _file_links(source, user):
        if item := _project(_get_parent(document), pin, user):
            return {"document": document, "revision": item["revision"]}
    return None


def _change_context(doctype, name, document):
    user = frappe.session.user
    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    target = check_target(doctype, name, user=user)
    if not target or not _can_edit_document(parent, user):
        frappe.throw(_("The attachment is unavailable."), frappe.PermissionError)
    return target, parent, user


def _already_linked(target, document, user):
    files = get_attachments(target.doctype, target.name)
    entries, _, _, _ = _selected(target, files, user, include_detached=True)
    return document in entries


@frappe.whitelist(methods=["POST"])
def attach(doctype: str, name: str, document: str) -> None:
    """Attach a readable document to the specified business record."""
    form_input: DeskAttachmentFormInput = {"doctype": doctype, "name": name, "document": document}
    target, parent, user = _change_context(**form_input)
    if not target_permission(target, user, "write"):
        frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
    linked = _already_linked(target, document, user)
    markers = frappe.get_all(c.REFERENCE, filters={
        **catalog.target_identity(target), "document": document, "relation": c.DETACHED_ATTACHMENT,
    }, pluck="name")
    if (not linked or markers) and not can_link_target(target, user, company=parent.get(c.COMPANY)):
        frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
    if not linked:
        if parent.get(c.OWNER_FIELD) == c.PROVIDER:
            catalog.link(document, doctype, name)
        else:
            catalog.insert_reference(document, target)
    for marker in markers:
        frappe.delete_doc(c.REFERENCE, marker, ignore_permissions=True)


@frappe.whitelist(methods=["POST"])
def detach(doctype: str, name: str, document: str) -> None:
    """Detach a document from the specified business record."""
    form_input: DeskAttachmentFormInput = {"doctype": doctype, "name": name, "document": document}
    target, _parent, user = _change_context(**form_input)
    if not _can_detach_target(target, user) or not _already_linked(target, document, user):
        frappe.throw(_("The attachment is unavailable."), frappe.PermissionError)
    catalog.insert_reference(document, target, relation=c.DETACHED_ATTACHMENT)
