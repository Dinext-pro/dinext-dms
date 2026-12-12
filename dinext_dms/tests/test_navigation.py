from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms.navigation import configure_navigation, get_workspace_hub, hub_target_access
from dinext_dms.tests.fixtures import READER, seed


class TestNavigation(FrappeTestCase):
    def test_cards_are_registered_once_and_follow_workspace_access(self):
        self.addCleanup(frappe.set_user, "Administrator")
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        configure_navigation()
        configure_navigation()

        workspace = frappe.get_doc("Workspace", "Document Management")
        self.assertEqual(sum(item.link_to == "dinext-attachments" for item in workspace.shortcuts), 1)
        blocks = frappe.parse_json(workspace.content)
        self.assertEqual(sum(block.get("id") == "dinext-dms-import" for block in blocks), 1)
        self.assertEqual(frappe.db.get_value("Workspace", "Documents", "title"), "My Documents")
        self.assertEqual(frappe.db.get_value("Workspace", "Document Management", "parent_page"), "Settings")
        self.assertEqual(
            self.cards("Settings", "/app/document-management"),
            [("Workspaces", "Document Management")],
        )
        frappe.set_user(READER)
        self.assertEqual(
            self.cards("Dinext", "/app/document-management-console"),
            [("My Work", "My Documents")],
        )
        with self.assertRaises(frappe.PermissionError):
            get_workspace_hub("Settings")

    def test_console_guard_uses_the_documents_workspace_visibility(self):
        target = SimpleNamespace(kind="Page", name="document-management-console")
        with patch("dinext_dms.navigation.desktop.get_workspace_sidebar_items", return_value={"pages": []}):
            self.assertIs(hub_target_access(target, "open"), False)
        with patch(
            "dinext_dms.navigation.desktop.get_workspace_sidebar_items",
            return_value={"pages": [{"name": "Documents"}]},
        ):
            self.assertIs(hub_target_access(target, "open"), True)
        self.assertIsNone(hub_target_access(target, "report_metadata"))

    def test_existing_card_gets_description_and_preserves_admin_edit(self):
        self.addCleanup(frappe.set_user, "Administrator")
        frappe.set_user("Administrator")
        configure_navigation()
        item = frappe.db.get_value(
            "Dinext Workspace Settings Item",
            {"parent": "Dinext", "target": "/app/document-management-console", "source_app": "dinext_dms"},
            "name",
        )
        for previous, expected in (
            ("", "Find documents and view their revisions."),
            ("Custom description", "Custom description"),
        ):
            frappe.db.set_value("Dinext Workspace Settings Item", item, "description", previous)
            configure_navigation()
            self.assertEqual(frappe.db.get_value("Dinext Workspace Settings Item", item, "description"), expected)

    def test_reconfiguration_preserves_the_site_administrators_settings(self):
        from dinext_dms import constants as c
        from dinext_dms.document_fields import CURRENT_REVISION, FIELD_VERSION_RULES
        from dinext_dms.navigation import ATTACHMENT_PAGE, SETTINGS_WORKSPACE
        from dinext_dms.setup import configure
        from dinext_dms.workflow_setup import INDEPENDENT_ACKNOWLEDGMENT

        frappe.set_user("Administrator")
        frappe.db.savepoint("dms_reconfiguration")
        self.addCleanup(frappe.clear_cache)
        self.addCleanup(frappe.db.rollback, save_point="dms_reconfiguration")
        frappe.db.set_value("Workspace", "Documents", "title", "Our library")
        workspace = frappe.get_doc("Workspace", SETTINGS_WORKSPACE)
        shortcut_labels = {row.label for row in workspace.shortcuts if row.link_to == ATTACHMENT_PAGE}
        content = [
            block for block in frappe.parse_json(workspace.content) or ()
            if block.get("id") != "dinext-dms-import"
            and not (block.get("type") == "shortcut" and block.get("data", {}).get("shortcut_name") in shortcut_labels)
        ]
        frappe.db.set_value("Workspace", workspace.name, {
            "parent_page": "Accounting", "content": frappe.as_json(content),
        })
        shortcut = {"parent": workspace.name, "link_to": ATTACHMENT_PAGE}
        frappe.db.delete("Workspace Shortcut", shortcut)
        frappe.db.set_value("Workflow", INDEPENDENT_ACKNOWLEDGMENT, "is_active", 0)
        state = next(row for row in frappe.get_meta(c.DOCUMENT, cached=False).states
                     if row.title == c.EFFECTIVE_STATUS)
        frappe.db.set_value("DocType State", state.name, "color", "Blue")

        settings = frappe.get_doc(c.SETTINGS)
        settings.set(c.LINK_DOCTYPES, [])
        rule = next((row for row in settings.get(FIELD_VERSION_RULES) if row.fieldname == "description"), None)
        if rule is None:
            rule = settings.append(FIELD_VERSION_RULES, {"fieldname": "description"})
        rule.mode = CURRENT_REVISION
        settings.save()

        for run in (1, 2):
            with self.subTest(run=run):
                # Frappe's physical schema updates commit the surrounding transaction.
                with (
                    patch.object(frappe.db, "updatedb"),
                    patch.object(frappe.db, "add_index"),
                    patch.object(frappe.db, "commit", side_effect=AssertionError("Unexpected commit during reconfiguration")),
                ):
                    configure()
                workspace.reload()
                settings.reload()
                self.assertEqual(frappe.db.get_value("Workspace", "Documents", "title"), "Our library")
                self.assertEqual(workspace.parent_page, "Accounting")
                self.assertFalse(frappe.db.exists("Workspace Shortcut", shortcut))
                self.assertEqual(frappe.parse_json(workspace.content), content)
                self.assertEqual(frappe.db.get_value("Workflow", INDEPENDENT_ACKNOWLEDGMENT, "is_active"), 0)
                self.assertEqual(
                    [row.color for row in frappe.get_meta(c.DOCUMENT, cached=False).states
                     if row.title == c.EFFECTIVE_STATUS], ["Blue"],
                )
                self.assertFalse(settings.get(c.LINK_DOCTYPES))
                self.assertEqual(
                    [row.mode for row in settings.get(FIELD_VERSION_RULES) if row.fieldname == "description"],
                    [CURRENT_REVISION],
                )

    @staticmethod
    def cards(hub, route):
        return [
            (section["section_key"], item["label"])
            for section in get_workspace_hub(hub)["sections"]
            for item in section["items"]
            if item["route"] == route
        ]
