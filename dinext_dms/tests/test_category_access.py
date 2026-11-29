from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_dms import constants as c
from dinext_dms.access import category_allowed


class TestCategoryAccess(TestCase):
    def category(self, roles=(), owner="author", only_me=0, departments=()):
        return frappe._dict(
            owner=owner, only_me=only_me,
            roles_with_access=[frappe._dict(role=role) for role in roles],
            departments_with_access=[frappe._dict(department=department) for department in departments],
        )

    def test_any_listed_role_grants_category_access(self):
        with patch.object(frappe, "get_cached_doc", return_value=self.category(roles=(c.EDITOR, c.APPROVER))):
            self.assertTrue(category_allowed("Test Category", "editor", {c.EDITOR}))
            self.assertTrue(category_allowed("Test Category", "reviewer", {c.APPROVER}))
            self.assertFalse(category_allowed("Test Category", "reader", {c.READER}))

    def test_empty_list_admits_a_reader_to_the_category(self):
        with patch.object(frappe, "get_cached_doc", return_value=self.category()):
            self.assertTrue(category_allowed("Test Category", "reader", {c.READER}))
            self.assertTrue(category_allowed("Test Category", "Administrator", set()))

    def test_category_owner_and_department_restrict_access_in_addition_to_role(self):
        category = self.category(roles=(c.READER,), only_me=1, departments=("Engineering",))
        with patch.object(frappe, "get_cached_doc", return_value=category):
            with patch("dinext_dms.access.get_user_departments", return_value={"Sales"}):
                self.assertFalse(category_allowed("Test Category", "author", {c.READER}))
            with patch("dinext_dms.access.get_user_departments", return_value={"Engineering"}):
                self.assertTrue(category_allowed("Test Category", "author", {c.READER}))
                self.assertFalse(category_allowed("Test Category", "reader", {c.READER}))
                self.assertFalse(category_allowed("Test Category", "author", {c.EDITOR}))

    def test_missing_category_is_rejected_for_administrator(self):
        with patch.object(frappe, "get_cached_doc", side_effect=frappe.DoesNotExistError):
            with patch.object(frappe, "clear_last_message"):
                self.assertFalse(category_allowed("Missing Category", "Administrator", set()))
