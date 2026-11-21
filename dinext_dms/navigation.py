"""Register the DMS entries in the Dinext Desk navigation."""

import frappe
from dinext_common import workspace_hub
from dinext_common.setup.hub_catalog import register_hub_items
from dinext_common.setup.workspace import ensure_default_dinext_hub_settings, nest_settings_children
from frappe.desk.desktop import get_workspace_sidebar_items

DOCUMENTS_WORKSPACE = "Documents"
SETTINGS_WORKSPACE = "Document Management"
CONSOLE_ROUTE = "/app/document-management-console"


def configure_navigation():
    if frappe.db.exists("Workspace", DOCUMENTS_WORKSPACE):
        # Keep the Workspace identity, its assigned roles and user preferences.
        frappe.db.set_value("Workspace", DOCUMENTS_WORKSPACE, "title", "My Documents", update_modified=False)
        frappe.clear_document_cache("Workspace", DOCUMENTS_WORKSPACE)

    ensure_default_dinext_hub_settings()
    nest_settings_children()
    register_hub_items(
        [
            {
                "section": "My Work",
                "element_type": "URL",
                "target": CONSOLE_ROUTE,
                "label": "My Documents",
                "icon": "folder-normal",
            },
        ],
        source_app="dinext_dms",
    )
    register_hub_items(
        [
            {
                "section": "Workspaces",
                "element_type": "Workspace",
                "target": SETTINGS_WORKSPACE,
                "label": SETTINGS_WORKSPACE,
                "icon": "folder-normal",
            },
        ],
        source_app="dinext_dms",
        settings_name="Settings",
    )


@frappe.whitelist()
def get_workspace_hub(settings_name=None):
    payload = workspace_hub.get_workspace_hub(settings_name)
    if not any(
        card["route"] == CONSOLE_ROUTE for section in payload["sections"] for card in section["items"]
    ):
        return payload

    # A Desk Page can accept direct links even when the catalog is absent from the sidebar.
    pages = get_workspace_sidebar_items()["pages"]
    if any(page.get("name") == DOCUMENTS_WORKSPACE for page in pages):
        return payload

    for section in payload["sections"]:
        section["items"] = [card for card in section["items"] if card["route"] != CONSOLE_ROUTE]
    payload["sections"] = [
        section for section in payload["sections"] if section["items"] or section["lists"]
    ]
    return payload


@frappe.whitelist()
def get_dinext_hub():
    return get_workspace_hub("Dinext")
