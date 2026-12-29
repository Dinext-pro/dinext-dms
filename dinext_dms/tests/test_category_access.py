from itertools import product
from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_dms import constants as c, scope_access as scope
from dinext_dms.access import category_allowed
from dinext_dms.scope_access import Access


class TestCategoryAccess(TestCase):
    def category(self, roles=(), full=(), owner="author", only_me=0, departments=(), full_departments=()):
        return frappe._dict(
            owner=owner, only_me=only_me,
            roles_with_access=[frappe._dict(role=role) for role in roles],
            departments_with_access=[frappe._dict(department=department) for department in departments],
            custom_dinext_full_roles=[frappe._dict(role=role) for role in full],
            custom_dinext_full_departments=[frappe._dict(department=department) for department in full_departments],
        )

    def test_any_listed_role_grants_category_read(self):
        with patch.object(frappe, "get_cached_doc", return_value=self.category(roles=(c.EDITOR, c.APPROVER))):
            self.assertTrue(category_allowed("Test Category", "editor", {c.EDITOR}))
            self.assertTrue(category_allowed("Test Category", "reviewer", {c.APPROVER}))
            self.assertFalse(category_allowed("Test Category", "reader", {c.READER}))

    def test_new_empty_category_denies_reader(self):
        with patch.object(frappe, "get_cached_doc", return_value=self.category()):
            self.assertFalse(category_allowed("Test Category", "reader", {c.READER}))
            self.assertTrue(category_allowed("Test Category", "Administrator", set()))

    def test_only_me_preserves_native_owner_access(self):
        category = self.category(roles=(c.READER,), only_me=1, departments=("Engineering",))
        with patch.object(frappe, "get_cached_doc", return_value=category):
            with patch.object(scope, "get_user_departments", return_value={"Engineering"}):
                self.assertTrue(category_allowed("Test Category", "author", {c.READER}))
                self.assertFalse(category_allowed("Test Category", "reader", {c.READER}))

    def test_either_assignment_applies_and_view_wins(self):
        category = self.category(roles=(c.EDITOR,), full=(c.EDITOR,), departments=("Engineering",))
        with patch.object(frappe, "get_cached_doc", return_value=category):
            with patch.object(scope, "get_user_departments", return_value={"Sales"}):
                self.assertEqual(scope.category_level("Test", "author", {c.EDITOR}), Access.FULL)
                self.assertEqual(scope.category_level("Test", "author", {c.READER}), Access.DENY)
            with patch.object(scope, "get_user_departments", return_value={"Engineering"}):
                self.assertEqual(scope.category_level("Test", "author", {c.EDITOR}), Access.READ)
                self.assertEqual(scope.category_level("Test", "author", set()), Access.READ)

    def test_missing_category_is_rejected_for_administrator(self):
        with patch.object(frappe, "get_cached_doc", side_effect=frappe.DoesNotExistError):
            with patch.object(frappe, "clear_last_message"):
                self.assertFalse(category_allowed("Missing Category", "Administrator", set()))

    def test_folder_cache_resolves_deep_paths_and_rejects_cycles(self):
        folders = {"Home": frappe._dict(name="Home", folder=None)}
        path = "Home"
        for depth in range(20):
            name = f"{path}/level{depth}"
            folders[name] = frappe._dict(name=name, folder=path, is_folder=1, custom_dinext_is_dms=1)
            path = name
        for position in range(1000):
            name = f"{path}/child{position}"
            folders[name] = frappe._dict(name=name, folder=path, is_folder=1, custom_dinext_is_dms=1)
        folders["Cycle A"] = frappe._dict(name="Cycle A", folder="Cycle B")
        folders["Cycle B"] = frappe._dict(name="Cycle B", folder="Cycle A")
        config = frappe._dict(name="access-id", folder="Home/level0", inherit=0, assignments='{}')
        with patch.object(frappe, "get_all", return_value=[config]) as database:
            rules = scope.FolderPolicies(folders)
            for count in (10, 100, 1000):
                for i in range(count):
                    self.assertEqual(rules.source(f"{path}/child{i}"), "Home/level0")
            self.assertIsNone(rules.source("Cycle A"))
            self.assertIsNone(rules.source("Cycle B"))
            database.assert_called_once()

    def test_all_category_and_folder_assignment_combinations(self):
        subject = scope.Subject(frozenset({"R"}), frozenset({"D"}))
        expected = ((Access.DENY, Access.READ, Access.FULL),
                    (Access.READ, Access.READ, Access.READ),
                    (Access.FULL, Access.READ, Access.FULL))
        cross_scope = ((Access.DENY, Access.DENY, Access.DENY),
                       (Access.DENY, Access.READ, Access.READ),
                       (Access.DENY, Access.READ, Access.FULL))

        def lists(role, department):
            return {
                "read_roles": ["R"] if role == Access.READ else [],
                "full_roles": ["R"] if role == Access.FULL else [],
                "read_departments": ["D"] if department == Access.READ else [],
                "full_departments": ["D"] if department == Access.FULL else [],
            }

        for cr, cd, fr, fd in product(Access, repeat=4):
            with self.subTest(category_role=cr, category_department=cd, folder_role=fr, folder_department=fd):
                category = scope.assignment_level(lists(cr, cd), subject)
                folder = scope.assignment_level(lists(fr, fd), subject)
                self.assertEqual(category, expected[cr][cd])
                self.assertEqual(folder, expected[fr][fd])
                with patch.object(scope, "category_level", return_value=category), patch.object(
                    scope, "folder_level", return_value=folder
                ):
                    self.assertEqual(
                        scope.scope_level("category", "folder", "editor"),
                        cross_scope[expected[cr][cd]][expected[fr][fd]],
                    )
