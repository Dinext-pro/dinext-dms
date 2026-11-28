from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_dms import constants as c
from dinext_dms.access import allowed_category_mode


class TestCategoryAccess(TestCase):
    def category(self, mode=c.CONTROLLED, roles=(), owner="author", only_me=0, departments=()):
        return frappe._dict(
            {c.CATEGORY_MODE: mode},
            owner=owner, only_me=only_me,
            roles_with_access=[frappe._dict(role=role) for role in roles],
            departments_with_access=[frappe._dict(department=department) for department in departments],
        )

    def test_any_listed_role_grants_category_access(self):
        with patch.object(frappe, "get_cached_doc", return_value=self.category(roles=(c.EDITOR, c.APPROVER))):
            self.assertEqual(allowed_category_mode("Test Category", "editor", {c.EDITOR}), c.CONTROLLED)
            self.assertEqual(allowed_category_mode("Test Category", "reviewer", {c.APPROVER}), c.CONTROLLED)
            self.assertIsNone(allowed_category_mode("Test Category", "reader", {c.READER}))

    def test_empty_list_admits_a_reader_to_the_category(self):
        with patch.object(frappe, "get_cached_doc", return_value=self.category(c.ARCHIVE)):
            self.assertEqual(allowed_category_mode("Test Category", "reader", {c.READER}), c.ARCHIVE)
            self.assertEqual(allowed_category_mode("Test Category", "Administrator", set()), c.ARCHIVE)

    def test_category_owner_and_department_restrict_access_in_addition_to_role(self):
        category = self.category(roles=(c.READER,), only_me=1, departments=("Engineering",))
        with patch.object(frappe, "get_cached_doc", return_value=category):
            with patch("dinext_dms.access.get_user_departments", return_value={"Sales"}):
                self.assertIsNone(allowed_category_mode("Test Category", "author", {c.READER}))
            with patch("dinext_dms.access.get_user_departments", return_value={"Engineering"}):
                self.assertEqual(allowed_category_mode("Test Category", "author", {c.READER}), c.CONTROLLED)
                self.assertIsNone(allowed_category_mode("Test Category", "reader", {c.READER}))
                self.assertIsNone(allowed_category_mode("Test Category", "author", {c.EDITOR}))

    def test_missing_category_is_rejected_for_administrator(self):
        with patch.object(frappe, "get_cached_doc", side_effect=frappe.DoesNotExistError):
            with patch.object(frappe, "clear_last_message"):
                self.assertIsNone(allowed_category_mode("Missing Category", "Administrator", set()))
