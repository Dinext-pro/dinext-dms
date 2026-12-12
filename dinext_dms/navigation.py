"""Register the DMS entries in the Dinext Desk navigation."""

import frappe
from dinext_common import workspace_hub
from dinext_dms import is_enabled
from dinext_common.setup.hub_catalog import DINEXT_HUB_SETTINGS, SETTINGS_HUB_SETTINGS, register_hub_items
from frappe.desk import desktop

from dinext_dms.access import can_import_attachments

DOCUMENTS_WORKSPACE = "Documents"
SETTINGS_WORKSPACE = "Document Management"
CONSOLE_ROUTE = "/app/document-management-console"
ATTACHMENT_PAGE = "dinext-attachments"
ATTACHMENT_SHORTCUT = "Add from Dinext Attachments"


def update_apps_page_context(context):
    if context.get("path") != "apps":
        return
    for app in context.get("apps") or ():
        if app.get("name") == "document_management":
            app["route"] = CONSOLE_ROUTE


def configure_navigation():
    if frappe.db.exists("Workspace", DOCUMENTS_WORKSPACE):
        # Keep the Workspace identity, its assigned roles and user preferences.
        frappe.db.set_value("Workspace", DOCUMENTS_WORKSPACE, "title", "My Documents", update_modified=False)
        frappe.clear_document_cache("Workspace", DOCUMENTS_WORKSPACE)

    if (
        frappe.db.exists("Workspace", SETTINGS_WORKSPACE)
        and frappe.db.exists("Workspace", "Settings")
        and frappe.db.get_value("Workspace", SETTINGS_WORKSPACE, "parent_page") != "Settings"
    ):
        frappe.db.set_value("Workspace", SETTINGS_WORKSPACE, "parent_page", "Settings", update_modified=False)
        frappe.clear_document_cache("Workspace", SETTINGS_WORKSPACE)
    _configure_attachment_shortcut()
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


def _configure_attachment_shortcut():
    workspace_name = frappe.db.get_value("Workspace", SETTINGS_WORKSPACE, "name", for_update=True)
    if not workspace_name:
        return

    workspace = frappe.get_doc("Workspace", workspace_name)
    shortcut = next((item for item in workspace.shortcuts if item.link_to == ATTACHMENT_PAGE), None)
    if shortcut is None:
        shortcut = workspace.append(
            "shortcuts", {"type": "Page", "link_to": ATTACHMENT_PAGE, "label": ATTACHMENT_SHORTCUT}
        )
        shortcut.db_insert()
        frappe.clear_document_cache("Workspace", workspace_name)

    content = frappe.parse_json(workspace.content) or []
    if not any(
        block.get("type") == "shortcut" and block.get("data", {}).get("shortcut_name") == shortcut.label
        for block in content
    ):
        content.insert(
            0, {"id": "dinext-dms-import", "type": "shortcut", "data": {"shortcut_name": shortcut.label, "col": 4}}
        )
        frappe.db.set_value("Workspace", workspace_name, "content", frappe.as_json(content), update_modified=False)
        frappe.clear_document_cache("Workspace", workspace_name)


@frappe.whitelist()
def get_desktop_page(page):
    result = desktop.get_desktop_page(page)
    if (
        frappe.parse_json(page).get("name") == SETTINGS_WORKSPACE
        and result.get("shortcuts")
        and not (is_enabled() and can_import_attachments(frappe.session.user))
    ):
        result["shortcuts"]["items"] = [
            item for item in result["shortcuts"]["items"] if item.get("link_to") != ATTACHMENT_PAGE
        ]
    return result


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


def _can_open_documents_console():
    # The Console is part of the Documents catalog even if its Page accepts direct links.
    pages = desktop.get_workspace_sidebar_items()["pages"]
    return any(page.get("name") == DOCUMENTS_WORKSPACE and not page.get("is_hidden") for page in pages)


def hub_target_access(target, check):
    if check == "open" and target.kind == "Page" and target.name == CONSOLE_ROUTE.rsplit("/", 1)[-1]:
        return _can_open_documents_console()
    return None


@frappe.whitelist()
def get_workspace_hub(settings_name=None, recent_routes=None):
    if hasattr(workspace_hub, "HubAccess"):
        return workspace_hub.get_workspace_hub(settings_name, recent_routes)

    payload = workspace_hub.get_workspace_hub(settings_name)
    if not any(card["route"] == CONSOLE_ROUTE for section in payload["sections"] for card in section["items"]):
        return payload
    if _can_open_documents_console():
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
