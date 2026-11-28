"""Use native document dates and incoming-folder settings with Dinext revisions."""

from datetime import date
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlencode

import frappe
from erpnext import get_default_company
from frappe import _

from dinext_dms import constants as c
from dinext_dms.access import (
    allowed_category_mode,
    company_allowed,
    document_allowed,
    permission_user,
    require_document,
    revision_allowed,
    roles,
)
from dinext_dms.identity import fingerprint
from dinext_dms.ingestion import ingest


def document_dates(expiry_date, review_date):
    """Normalize native Date values from Desk, database rows or an archive manifest."""
    result = {}
    for field, value in (("expiry_date", expiry_date), ("review_date", review_date)):
        if isinstance(value, date):
            value = date.isoformat(value)
        try:
            result[field] = date.fromisoformat(value).isoformat() if value not in (None, "") else None
        except (ValueError, TypeError):
            frappe.throw(_("Enter a valid expiry date and review date."))
    return result


@frappe.whitelist(methods=["POST"])
def set_document_dates(document, expiry_date, review_date):
    from dinext_dms.document_fields import edit_managed, stamp

    parent = frappe.get_doc(c.DOCUMENT, document)
    require_document(parent, "edit")
    revision = frappe.get_doc(c.REVISION, parent.get(c.EFFECTIVE) or parent.get(c.WORKING))
    dates = document_dates(expiry_date, review_date)
    edit_managed(document, revision.name, dates, stamp(parent, revision), operation_id=frappe.generate_hash(length=24))
    return {"document": document, **dates}


def can_receive_reminder(document, owner):
    """Return the title and console URL of a revision the owner can read."""
    if not owner or owner == "Guest" or not frappe.db.get_value("User", owner, "enabled"):
        return None
    parent = frappe.get_doc(c.DOCUMENT, document)
    with permission_user(owner):
        if owner != parent.owner or not document_allowed(parent, owner):
            return None
        for field in (c.EFFECTIVE, c.WORKING):
            if name := parent.get(field):
                revision = frappe.get_doc(c.REVISION, name)
                if revision_allowed(revision, owner, parent=parent):
                    query = urlencode({"document": parent.name, "revision": revision.name})
                    return {"title": revision.title or parent.name, "link": f"/app/document-management-console?{query}"}
    return None


def ingest_folder_file(path, category, source=None):
    """Called by the native folder worker after switching to the configured owner."""
    owner = frappe.session.user
    mode = allowed_category_mode(category, owner, roles(owner))
    if not mode:
        frappe.throw(_("Select an accessible folder ingestion category with a document mode."))
    company = get_default_company(owner)
    if not company_allowed(company, owner):
        frappe.throw(_("Set an allowed default company for the folder ingestion owner."))
    from document_management.frappe_document_management.utils.folder_ingestion import input_stream

    path = Path(path).absolute()
    with input_stream(path, source) as stream:
        content = stream.read(c.MAX_FILE_SIZE + 1)
    revision = ingest(
        filename=path.name,
        content=content,
        operation_id=fingerprint(["folder", str(path), sha256(content).hexdigest()]),
        title=path.stem,
        company=company,
        category=category,
        management_mode=mode,
    )
    return {"docname": revision.document}
