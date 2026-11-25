"""Install app-owned roles and fields on the upstream document types."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from dinext_dms import constants as c
from dinext_dms.navigation import configure_navigation


def configure():
    from dinext_dms.access import PROTECTED_DOCTYPES, require_no_protected_shares

    require_no_protected_shares(PROTECTED_DOCTYPES)
    _configure_minimal_site()
    for role in c.ROLES:
        if not frappe.db.exists("Role", role):
            frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(
                ignore_permissions=True
            )
    fields = {
        c.DOCUMENT: [
            _field(c.OWNER_FIELD, "Document Provider", "Data", no_copy=1),
            _field(c.MANAGEMENT_MODE, "Document Mode", "Select", options="\nArchive\nControlled", no_copy=1),
            _field(c.COMPANY, "Company", "Link", options="Company", ignore_user_permissions=1, no_copy=1),
            _field(c.TARGET_DOCTYPE, "Primary Context Type", "Link", options="DocType", no_copy=1),
            _field(c.TARGET_NAME, "Primary Context", "Dynamic Link", options=c.TARGET_DOCTYPE, no_copy=1),
            _field(c.TARGET_CREATION, "Primary Context Creation", "Datetime", no_copy=1),
            _field(c.EFFECTIVE, "Effective Revision", "Link", options=c.REVISION, no_copy=1),
            _field(c.WORKING, "Working Revision", "Link", options=c.REVISION, no_copy=1),
            _field(c.TAGS_FIELD, "Tags", "Table", options=c.TAG_LINK, no_copy=1),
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
    from dinext_dms.sharing import configure as configure_sharing

    configure_sharing()
    configure_navigation()


def _configure_minimal_site():
    if not frappe.conf.get("dinext_dms_minimal_site") or frappe.conf.get("server_script_enabled"):
        return

    # Common imports this Issue routing fixture on migrate. Stock Frappe tries
    # to execute it for every ToDo before the script can check reference_type.
    script = frappe.db.get_value(
        "Server Script",
        {"name": "IssueAssignUserGroup", "reference_doctype": "ToDo",
         "script_type": "DocType Event", "doctype_event": "After Save", "disabled": 0},
        ["name", "script"],
        as_dict=True,
    )
    if script and script.script.startswith('if doc.reference_type == "Issue"'):
        frappe.db.set_value("Server Script", script.name, "disabled", 1)
        frappe.cache.delete_value("server_script_map")


def _field(fieldname, label, fieldtype, **options):
    return {
        "fieldname": fieldname,
        "label": label,
        "fieldtype": fieldtype,
        "read_only": 1,
        "hidden": 1,
        **options,
    }
