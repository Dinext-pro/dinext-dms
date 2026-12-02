from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_dms import approver_selection as selection, constants as c


class TestSelectedApprovers(TestCase):
    @patch.object(selection, "frappe")
    def test_category_inherits_or_overrides_the_global_switch(self, db):
        for value, global_enabled, expected in (
            (None, 0, False), ("Inherit", 1, True), ("Enabled", 0, True), ("Disabled", 1, False),
        ):
            with self.subTest(value=value, global_enabled=global_enabled):
                db.get_cached_value.return_value = value
                db.db.get_single_value.return_value = global_enabled
                self.assertEqual(selection.enabled("Test category"), expected)

    @patch.object(selection, "enabled", return_value=True)
    @patch.object(selection, "frappe")
    def test_draft_saves_unique_active_users_from_all_three_sources(self, db, _enabled):
        revision = frappe._dict(category="Test category")
        fields = {
            c.APPROVAL_USERS: [{"user": "one"}, {"user": "two"}],
            c.APPROVAL_GROUPS: [{"user_group": "Group 1"}],
            c.APPROVAL_DEPARTMENTS: [{"department": "Department 1"}],
        }

        def get_all(doctype, filters, pluck):
            if doctype == "User Group Member":
                self.assertEqual((filters["parenttype"], filters["parentfield"]), ("User Group", "user_group_members"))
                return ["two", "three", "disabled"]
            if doctype == "Employee":
                self.assertEqual((filters["status"], filters["department"]), ("Active", ("in", ["Department 1"])))
                return ["one", "four"]
            self.assertEqual(doctype, "User")
            self.assertEqual(set(filters["name"][1]), {"one", "two", "three", "four", "disabled"})
            self.assertEqual((filters["enabled"], filters["user_type"]), (1, "System User"))
            return ["two", "one", "four", "three"]

        db.get_all.side_effect = get_all
        with patch.object(selection, "snapshot_fields", return_value=fields):
            self.assertEqual(selection.draft_users(revision), ["four", "one", "three", "two"])

    def test_disabled_scenario_does_not_query_membership(self):
        revision = frappe._dict(category="Test category")
        fields = {c.APPROVAL_GROUPS: [{"user_group": "Group 1"}]}
        with (
            patch.object(selection, "snapshot_fields", return_value=fields),
            patch.object(selection, "enabled", return_value=False),
            patch.object(selection, "frappe") as db,
        ):
            self.assertEqual(selection.draft_users(revision), [])
        db.get_all.assert_not_called()
