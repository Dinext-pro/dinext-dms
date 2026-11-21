import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms.navigation import configure_navigation, get_workspace_hub
from dinext_dms.tests.fixtures import READER, seed


class TestNavigation(FrappeTestCase):
    def test_cards_are_registered_once_and_follow_workspace_access(self):
        self.addCleanup(frappe.set_user, "Administrator")
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        configure_navigation()
        configure_navigation()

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

    @staticmethod
    def cards(hub, route):
        return [
            (section["section_key"], item["label"])
            for section in get_workspace_hub(hub)["sections"]
            for item in section["items"]
            if item["route"] == route
        ]
