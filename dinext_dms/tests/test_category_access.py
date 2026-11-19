from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_dms import constants as c
from dinext_dms.access import allowed_category_mode


class TestCategoryAccess(TestCase):
    def test_any_listed_role_grants_category_access(self):
        category = [c.CONTROLLED, [frappe._dict(role=c.EDITOR), frappe._dict(role=c.APPROVER)]]
        with patch.object(frappe, "get_cached_value", return_value=category) as get_category:
            self.assertEqual(allowed_category_mode("Test Category", "editor", {c.EDITOR}), c.CONTROLLED)
            self.assertEqual(allowed_category_mode("Test Category", "reviewer", {c.APPROVER}), c.CONTROLLED)
            self.assertIsNone(allowed_category_mode("Test Category", "reader", {c.READER}))
            get_category.assert_called_with(
                c.CATEGORY, "Test Category", [c.CATEGORY_MODE, "roles_with_access"]
            )

    def test_empty_role_list_requires_administrator(self):
        with patch.object(frappe, "get_cached_value", return_value=[c.ARCHIVE, []]):
            self.assertIsNone(allowed_category_mode("Test Category", "manager", {*c.ROLES, "System Manager"}))
            self.assertEqual(allowed_category_mode("Test Category", "Administrator", set()), c.ARCHIVE)

    def test_missing_category_is_rejected_for_administrator(self):
        with patch.object(frappe, "get_cached_value", return_value=None):
            self.assertIsNone(allowed_category_mode("Missing Category", "Administrator", set()))
