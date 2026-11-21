"""Install app-owned roles and fields on the upstream document types."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from dinext_dms import constants as c
from dinext_dms.navigation import configure_navigation


def configure():
    from document_management.install import configure_managed_global_search, configure_version_uniqueness
    from frappe.core.doctype.file import file as file_controller
    from document_management.managed import RAW_DOCTYPES, require_no_protected_shares

    from dinext_dms.access import PROTECTED_DOCTYPES

    if not (
        callable(getattr(file_controller, "insert_managed_file", None))
        and callable(getattr(file_controller.File, "get_managed_content", None))
    ):
        frappe.throw(frappe._("Install the Dinext Platform managed file support before enabling DMS."))
    require_no_protected_shares((*PROTECTED_DOCTYPES, *RAW_DOCTYPES))
    for role in c.ROLES:
        if not frappe.db.exists("Role", role):
            frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
                ignore_permissions=True
            )
    fields = {
        c.DOCUMENT: [
            _field(c.MANAGEMENT_MODE, "Document Mode", "Select", options="\nArchive\nControlled"),
            _field(c.COMPANY, "Company", "Link", options="Company"),
            _field(c.TARGET_DOCTYPE, "Primary Context Type", "Link", options="DocType"),
            _field(c.TARGET_NAME, "Primary Context", "Dynamic Link", options=c.TARGET_DOCTYPE),
            _field(c.TARGET_CREATION, "Primary Context Creation", "Datetime"),
            _field(c.EFFECTIVE, "Effective Revision", "Link", options=c.REVISION),
            _field(c.WORKING, "Working Revision", "Link", options=c.REVISION),
        ],
        c.CATEGORY: [
            _field(
                c.CATEGORY_MODE,
                "Dinext Document Mode",
                "Select",
                options="\nArchive\nControlled",
                read_only=0,
                hidden=0,
            ),
        ],
    }
    for doctype in ("Project", "Task", "Contract", "CRM Deal"):
        if frappe.db.exists("DocType", doctype):
            fields[doctype] = [
                _field("custom_dinext_documents_tab", "Documents", "Tab Break", hidden=0, read_only=0),
                _field(
                    "custom_dinext_documents_content",
                    "Related Documents",
                    "HTML",
                    hidden=0,
                    read_only=0,
                    insert_after="custom_dinext_documents_tab",
                ),
            ]
    from dinext_dms.evidence import EVIDENCE_FIELD

    if frappe.conf.get("dinext_dms_invoice_evidence"):
        fields["Purchase Invoice"] = [
            _field(EVIDENCE_FIELD, "Document Evidence Manifest", "Long Text", permlevel=1)
        ]
    create_custom_fields(fields, update=True)
    configure_version_uniqueness()
    configure_managed_global_search()
    configure_navigation()


def _field(fieldname, label, fieldtype, **options):
    return {
        "fieldname": fieldname,
        "label": label,
        "fieldtype": fieldtype,
        "read_only": 1,
        "hidden": 1,
        **options,
    }
