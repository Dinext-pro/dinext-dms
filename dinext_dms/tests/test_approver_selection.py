from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_dms import approver_selection as selection, constants as c


class TestSelectedApprovers(TestCase):
    @patch.object(selection, "frappe")
    def test_category_inherits_or_overrides_the_global_switch(self, db):
        for policy, results in (
            (None, (False, False, True)),
            ("Inherit", (False, False, True)),
            ("Enabled", (True, True, True)),
            ("Disabled", (False, False, False)),
        ):
            for global_enabled, expected in zip((None, 0, 1), results):
                with self.subTest(policy=policy, global_enabled=global_enabled):
                    db.get_cached_value.return_value = policy
                    db.db.get_single_value.return_value = global_enabled
                    self.assertEqual(selection.enabled("Test category"), expected)

    @patch.object(selection, "frappe")
    def test_missing_category_uses_the_global_switch(self, db):
        db.db.get_single_value.return_value = 1

        self.assertTrue(selection.enabled(None))
        db.get_cached_value.assert_not_called()

    @patch.object(selection, "enabled", return_value=True)
    @patch.object(selection, "frappe")
    def test_each_source_resolves_active_desk_users_and_combining_them_removes_overlap(self, db, _enabled):
        revision = frappe._dict(category="Test category")
        users = c.APPROVAL_USERS
        groups = c.APPROVAL_GROUPS
        departments = c.APPROVAL_DEPARTMENTS
        fields = {
            users: [
                {"user": "direct"}, {"user": "shared"}, {"user": "inactive"},
                {"user": "website"}, {"user": "Guest"},
            ],
            groups: [{"user_group": "Group A"}, {"user_group": "Group B"}],
            departments: [{"department": "Department A"}, {"department": "Department B"}],
        }

        def get_all(doctype, filters, pluck):
            if doctype == "User Group Member":
                self.assertEqual(filters, {
                    "parenttype": "User Group", "parentfield": "user_group_members",
                    "parent": ("in", ["Group A", "Group B"]),
                })
                self.assertEqual(pluck, "user")
                return ["group-two", "shared", "group-one", "inactive"]
            if doctype == "Employee":
                self.assertEqual(filters, {
                    "status": "Active", "department": ("in", ["Department A", "Department B"]),
                    "user_id": ("is", "set"),
                })
                self.assertEqual(pluck, "user_id")
                return ["department-two", "shared", "department-one", "website", None]
            self.assertEqual(doctype, "User")
            self.assertEqual(pluck, "name")
            self.assertEqual((filters["enabled"], filters["user_type"]), (1, "System User"))
            names = filters["name"][1]
            self.assertNotIn("Guest", names)
            self.assertNotIn(None, names)
            return [
                user for user in ("shared", "group-two", "department-two", "direct", "group-one", "department-one")
                if user in names
            ]

        db.get_all.side_effect = get_all
        for source_fields, sources, expected in (
            ((users,), [], ["direct", "shared"]),
            ((groups,), ["User Group Member"], ["group-one", "group-two", "shared"]),
            ((departments,), ["Employee"], ["department-one", "department-two", "shared"]),
            (
                (users, groups, departments), ["User Group Member", "Employee"],
                ["department-one", "department-two", "direct", "group-one", "group-two", "shared"],
            ),
        ):
            with self.subTest(source_fields=source_fields):
                db.get_all.reset_mock()
                selected = {field: fields[field] for field in source_fields}
                with patch.object(selection, "snapshot_fields", return_value=selected):
                    self.assertEqual(selection.draft_users(revision), expected)
                self.assertEqual([query.args[0] for query in db.get_all.call_args_list], [*sources, "User"])

    def test_empty_selection_and_empty_directory_results_resolve_to_no_users(self):
        revision = frappe._dict(category="Test category")
        for fields, queried in (({}, []), ({c.APPROVAL_DEPARTMENTS: [{"department": "Empty"}]}, ["Employee"])):
            with (
                self.subTest(fields=fields),
                patch.object(selection, "snapshot_fields", return_value=fields),
                patch.object(selection, "enabled", return_value=True),
                patch.object(selection, "frappe") as db,
            ):
                db.get_all.return_value = []
                self.assertEqual(selection.draft_users(revision), [])
                self.assertEqual([query.args[0] for query in db.get_all.call_args_list], queried)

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
