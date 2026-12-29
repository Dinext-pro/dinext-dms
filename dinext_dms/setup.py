"""Install app-owned roles and fields on the upstream document types."""

import json

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.custom.doctype.property_setter.property_setter import make_property_setter

from dinext_dms import console_settings
from dinext_dms import constants as c
from dinext_dms.document_fields import (
    DEFAULT_FIELD_VERSION_RULE,
    FIELD_RULE,
    FIELD_RULES,
    FIELD_VERSION_RULE,
    FIELD_VERSION_RULES,
)


def configure():
    from dinext_dms.access import PROTECTED_DOCTYPES, require_no_protected_shares
    from dinext_dms.document_states import configure_document_states
    from dinext_dms.versions import configure_fields as configure_version_fields
    from dinext_dms.workflow_setup import configure_acknowledgment_route, configure_approval_route

    require_no_protected_shares(PROTECTED_DOCTYPES)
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
            _field(c.EFFECTIVE_DATE, "Effective Date", "Date", insert_after="review_date",
                   hidden=0, read_only=0, no_copy=1,
                   depends_on=f"eval:doc.{c.OWNER_FIELD} == '{c.PROVIDER}'"),
            _field(
                c.APPROVAL_TAB, "Workflow", "Tab Break", insert_after="ocr_content", hidden=0, read_only=0,
                depends_on=f"eval:doc.{c.OWNER_FIELD} == '{c.PROVIDER}'",
            ),
            _field(c.REVIEW_REQUESTED, "Request Review", "Check", insert_after=c.APPROVAL_TAB,
                   is_virtual=1, no_copy=1, hidden=0, read_only=0),
            _field(c.ACK_REQUESTED, "Request Acknowledgment", "Check", insert_after=c.REVIEW_REQUESTED,
                   is_virtual=1, no_copy=1, hidden=0, read_only=0),
            _field(c.APPROVAL_SECTION, "Approvers", "Section Break", insert_after=c.ACK_REQUESTED,
                   depends_on="eval:doc.__dinext_approver_selection_enabled", hidden=0, read_only=0),
            _field(
                c.APPROVAL_USERS, "Approver Users", "Table MultiSelect", options="User Group Member",
                insert_after=c.APPROVAL_SECTION, hidden=0, read_only=0, no_copy=1,
            ),
            _field(
                c.APPROVAL_GROUPS, "Approver Groups", "Table MultiSelect", options="Dinext DMS Approval Group",
                insert_after=c.APPROVAL_USERS, hidden=0, read_only=0, no_copy=1,
            ),
            _field(
                c.APPROVAL_DEPARTMENTS, "Approver Departments", "Table MultiSelect",
                options="Document Department Access",
                insert_after=c.APPROVAL_GROUPS, hidden=0, read_only=0, no_copy=1,
            ),
        ],
        "Document Chat Session": [
            _field(c.OWNER_FIELD, "Document Provider", "Data", no_copy=1, insert_after="user"),
        ],
        c.SETTINGS: [
            _field(
                console_settings.PAGE_SIZE_FIELD, "DMS Results Page Size", "Int",
                default=str(console_settings.DEFAULT_PAGE_SIZE),
                insert_after="enable_full_text_search", hidden=0, read_only=0,
                description="Number of cards loaded at a time in Document Management Console.",
            ),
            _field(
                "custom_dinext_ai_options", "Dinext AI Connection Options", "Code", options="JSON",
                insert_after="openai_compatible_api_key", hidden=0, read_only=0,
            ),
            _field(
                "custom_dinext_link_rules_section", "Document Link Rules", "Section Break",
                insert_after="ai_endpoint", hidden=0, read_only=0,
            ),
            _field(
                c.LINK_RULES, "Document Link Rules", "Table", options=c.LINK_RULE,
                insert_after="custom_dinext_link_rules_section", hidden=0, read_only=0,
            ),
            _field(
                c.ALLOW_WITHOUT_PRIMARY_READ, "Allow DMS Access Without Primary Record Read", "Check",
                default="0", insert_after=c.LINK_RULES, hidden=0, read_only=0,
            ),
            _field(
                "custom_dinext_field_version_section", "Document Field Versioning", "Section Break",
                insert_after=c.ALLOW_WITHOUT_PRIMARY_READ, hidden=0, read_only=0,
            ),
            _field(
                FIELD_VERSION_RULES, "Document Field Versioning", "Table", options=FIELD_VERSION_RULE,
                insert_after="custom_dinext_field_version_section", hidden=0, read_only=0,
                description="Use the All Other Fields rule for fields without a specific rule.",
            ),
            _field(
                c.APPROVAL_SELECTION_ENABLED, "Assign Approvers per Document", "Check", default="0",
                insert_after=FIELD_VERSION_RULES, hidden=0, read_only=0,
            ),
        ],
        c.CATEGORY: [
            *_category_permission_fields(),
            _field(
                c.CATEGORY_MODE,
                "Dinext Document Mode",
                "Select",
                options="\nArchive\nControlled",
            ),
            _field(FIELD_RULES, "Document Field Rules", "Table", options=FIELD_RULE,
                   insert_after="roles_with_access", hidden=0, read_only=0),
            _field(
                c.APPROVAL_SELECTION_POLICY, "Document Approver Selection", "Select",
                options="Inherit\nEnabled\nDisabled", default="Inherit",
                insert_after=FIELD_RULES, hidden=0, read_only=0,
            ),
        ],
    }
    configure_document_folder_index()
    create_custom_fields(fields, update=True)
    configure_category_permission_editor()
    configure_document_details()
    console_settings.configure_default()
    configure_version_fields()
    configure_file_marker()
    configure_file_folder_index()
    configure_link_doctypes()
    configure_field_versioning()
    _set_document_field_defaults()
    configure_document_states()
    from dinext_dms.sharing import configure as configure_sharing

    configure_sharing()
    configure_approval_route()
    configure_acknowledgment_route()


def configure_document_details():
    create_custom_fields({c.DOCUMENT: [
        _field(c.DOCUMENT_DATA_TAB, "Data", "Tab Break"),
        _field(c.REVISION_AUTHOR, "Author", "Data", insert_after="title", hidden=0, is_virtual=1),
    ]}, update=True)

    meta = frappe.get_meta(c.DOCUMENT, cached=False)
    current = [field.fieldname for field in meta.fields]
    order = [c.DOCUMENT_DATA_TAB]
    for fieldname in current:
        if fieldname in (c.DOCUMENT_DATA_TAB, c.REVISION_AUTHOR):
            continue
        order.append(fieldname)
        if fieldname == "title":
            order.append(c.REVISION_AUTHOR)

    saved_order = json.loads(meta.get("field_order") or "[]")
    if current == order and saved_order[:1] == [c.DOCUMENT_DATA_TAB]:
        return

    value = json.dumps(order)
    existing = frappe.db.get_value("Property Setter", {
        "doc_type": c.DOCUMENT, "doctype_or_field": "DocType", "property": "field_order",
    })
    if existing:
        setter = frappe.get_doc("Property Setter", existing, for_update=True)
        setter.value = value
        setter.save(ignore_permissions=True)
    else:
        make_property_setter(c.DOCUMENT, None, "field_order", value, "Data", for_doctype=True,
                             is_system_generated=False)


def configure_file_marker():
    from dinext_dms.file_markers import IS_DMS

    create_custom_fields({"File": [
        _field(IS_DMS, "Is DMS", "Check", insert_after="is_folder", hidden=0, read_only=0,
               read_only_depends_on="eval:!doc.is_folder", default="0", no_copy=1, search_index=1,
               in_standard_filter=1),
    ]}, update=True)


def configure_document_folder_index():
    if not frappe.db.table_exists(c.DOCUMENT):
        return
    folder = frappe.get_meta(c.DOCUMENT, cached=False).get_field("folder")
    if not folder:
        return

    if not folder.search_index:
        make_property_setter(c.DOCUMENT, "folder", "search_index", 1, "Check")

    if frappe.db.has_column(c.DOCUMENT, "folder") and not frappe.db.get_column_index(
        f"tab{c.DOCUMENT}", "folder"
    ):
        frappe.db.add_index(c.DOCUMENT, ["folder"])


def configure_file_folder_index():
    if frappe.db.table_exists("File") and frappe.db.has_column("File", "folder"):
        frappe.db.add_index("File", ["folder"])


def _category_permission_fields():
    from dinext_dms import scope_access as access

    return [
        _field(access.FULL_ROLES, "Roles with Full Access", "Table MultiSelect",
               options="Document Role Access", insert_after=access.ROLE_ROWS),
        _field(access.FULL_DEPARTMENTS, "Departments with Full Access", "Table MultiSelect",
               options="Document Department Access", insert_after=access.DEPARTMENT_ROWS),
        _field("custom_dinext_access_initialized", "Category Permissions Initialized", "Check", default="0", no_copy=1),
    ]


def configure_category_permission_editor():
    # This field is a presentation-only Button on older sites and an HTML host on new ones.
    create_custom_fields({c.CATEGORY: [
        _field("custom_dinext_category_access", "Permissions", "HTML",
               insert_after="only_me", hidden=0, read_only=0),
    ]}, ignore_validate=True, update=True)


def install_default_categories():
    """Populate the editable category catalog on first installation."""
    titles = frappe.get_file_json(frappe.get_app_path("dinext_dms", "defaults", "document_categories.json"))
    language = frappe.get_system_settings("language") or "en"
    for title in titles:
        localized = frappe._(title, lang=language, context=c.CATEGORY)
        russian = frappe._(title, lang="ru", context=c.CATEGORY)
        names = sorted({title, localized, russian})
        if not frappe.get_all(
            c.CATEGORY,
            or_filters={"name": ("in", names), "category_name": ("in", names)},
            limit=1,
        ):
            from dinext_dms.scope_access import ALL_USER_ROLE, FULL_ROLES, ROLE_ROWS

            frappe.get_doc({
                "doctype": c.CATEGORY, "category_name": localized,
                ROLE_ROWS: [{"role": ALL_USER_ROLE}], FULL_ROLES: [{"role": ALL_USER_ROLE}],
            }).insert(ignore_if_duplicate=True)


def configure_link_doctypes():
    """Install the setting and seed it once, including on existing sites."""
    key = {"dt": c.SETTINGS, "fieldname": c.LINK_DOCTYPES}
    if frappe.db.exists("Custom Field", key):
        return
    create_custom_fields({c.SETTINGS: [
        _field(
            c.LINK_DOCTYPES, "DMS Link DocTypes", "Table MultiSelect", options="User Select Document Type",
            insert_after=c.LINK_RULES, hidden=0, read_only=0,
            description="Leave empty to allow links to all supported DocTypes.",
        ),
    ]})
    settings = frappe.get_doc(c.SETTINGS, c.SETTINGS, for_update=True)
    defaults = frappe.get_file_json(frappe.get_app_path("dinext_dms", "defaults", "link_doctypes.json"))
    installed = set(frappe.get_all("DocType", {"name": ("in", defaults), "istable": 0}, pluck="name"))
    for doctype in defaults:
        if doctype in installed:
            settings.append(c.LINK_DOCTYPES, {"document_type": doctype}).insert(ignore_permissions=True)
    frappe.clear_document_cache(c.SETTINGS, c.SETTINGS)


def configure_field_versioning():
    """Initialize the settings table once, preserving any existing field-specific rules."""
    settings = frappe.get_doc(c.SETTINGS, c.SETTINGS, for_update=True)
    configured = {row.fieldname for row in settings.get(FIELD_VERSION_RULES)}
    if DEFAULT_FIELD_VERSION_RULE in configured:
        return

    defaults = frappe.get_file_json(frappe.get_app_path("dinext_dms", "defaults", "field_versioning.json"))
    for rule in defaults:
        if rule["fieldname"] not in configured:
            settings.append(FIELD_VERSION_RULES, rule).insert(ignore_permissions=True)
    frappe.clear_document_cache(c.SETTINGS, c.SETTINGS)


def _set_document_field_defaults():
    checks = {
        "hidden": ("tab_versions", "sb_party"),
        "allow_on_submit": (
            "expiry_date", "review_date", c.ACK_REQUESTED, "ocr_content", "folder",
            "only_me", "roles_with_access", "departments_with_access",
        ),
    }
    for property_name, fieldnames in checks.items():
        for fieldname in fieldnames:
            settings = {"doc_type": c.DOCUMENT, "field_name": fieldname, "property": property_name}
            if not frappe.db.exists("Property Setter", settings):
                make_property_setter(c.DOCUMENT, fieldname, property_name, 1, "Check")


def _field(fieldname, label, fieldtype, **options):
    return {
        "fieldname": fieldname,
        "label": label,
        "fieldtype": fieldtype,
        "read_only": 1,
        "hidden": 1,
        **options,
    }
