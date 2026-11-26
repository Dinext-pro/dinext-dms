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
        c.SETTINGS: [
            _field(
                "custom_dinext_link_rules_section", "Document Link Rules", "Section Break",
                insert_after="ai_endpoint", hidden=0, read_only=0,
            ),
            _field(
                c.LINK_RULES, "Document Link Rules", "Table", options=c.LINK_RULE,
                insert_after="custom_dinext_link_rules_section", hidden=0, read_only=0,
            ),
            *_yandex_settings_fields(),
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
    create_custom_fields(fields, update=True)
    from dinext_dms.sharing import configure as configure_sharing

    configure_sharing()
    configure_navigation()


def _yandex_settings_fields():
    from dinext_dms.rag_config import API_KEY_FIELD, KEY_FILE_FIELD, PROXY_FIELD

    compatible_providers = (
        "eval:doc.chat_provider=='OpenAI Compatible' && doc.embedding_provider=='OpenAI Compatible'"
    )
    return [
        _field(
            KEY_FILE_FIELD, "Yandex Authorized Key File", "Data", insert_after=API_KEY_FIELD,
            description="Absolute server path to the authorized JSON key for IAM token renewal.",
            depends_on=compatible_providers, hidden=0, read_only=0,
        ),
        _field(
            PROXY_FIELD, "Yandex HTTPS Proxy", "Password", insert_after=KEY_FILE_FIELD,
            description="Optional HTTP or HTTPS proxy URL for Yandex AI Studio and IAM.",
            depends_on=compatible_providers, hidden=0, read_only=0,
        ),
    ]


def _field(fieldname, label, fieldtype, **options):
    return {
        "fieldname": fieldname,
        "label": label,
        "fieldtype": fieldtype,
        "read_only": 1,
        "hidden": 1,
        **options,
    }
