"""Install app-owned roles and fields on the upstream document types."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from dinext_dms import constants as c
from dinext_dms.navigation import configure_navigation


def configure():
    from dinext_dms.access import PROTECTED_DOCTYPES, require_no_protected_shares

    require_no_protected_shares(PROTECTED_DOCTYPES)
    for role in c.ROLES:
        if not frappe.db.exists("Role", role):
            frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
                ignore_permissions=True
            )
    fields = {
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
