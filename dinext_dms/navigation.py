"""Register the DMS entries in the Dinext Desk navigation."""

import frappe
from dinext_common import workspace_hub
from dinext_common.setup.hub_catalog import DINEXT_HUB_SETTINGS, SETTINGS_HUB_SETTINGS, register_hub_items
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
    _register_card(
        DINEXT_HUB_SETTINGS,
        {
            "section": "My Work",
            "element_type": "URL",
            "target": CONSOLE_ROUTE,
            "label": "My Documents",
            "description": "Find documents and view their revisions.",
            "icon": "folder-normal",
        },
    )
    _register_card(
        SETTINGS_HUB_SETTINGS,
        {
            "section": "Workspaces",
            "element_type": "Workspace",
            "target": SETTINGS_WORKSPACE,
            "label": SETTINGS_WORKSPACE,
            "description": "Manage document categories and tags.",
            "icon": "folder-normal",
        },
    )


def _register_card(hub_name, card):
    register_hub_items([card], source_app="dinext_dms", settings_name=hub_name)
    item = frappe.db.get_value(
        "Dinext Workspace Settings Item",
        {
            "parent": hub_name,
            "parenttype": "Dinext Workspace Settings",
            "parentfield": "items",
            "element_type": card["element_type"],
            "target": card["target"],
            "source_app": "dinext_dms",
        },
        ["name", "description"],
        as_dict=True,
    )
    # Registration preserves administrator edits. Fill in cards installed before descriptions were added.
    if item and not item.description:
        frappe.db.set_value("Dinext Workspace Settings Item", item.name, "description", card["description"])
        frappe.clear_document_cache("Dinext Workspace Settings", hub_name)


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
