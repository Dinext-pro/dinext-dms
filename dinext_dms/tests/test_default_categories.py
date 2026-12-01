from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import constants as c

INSTALLER = "dinext_dms.setup.install_default_categories"


def _categories():
    return {
        row.name: row
        for row in frappe.get_all(c.CATEGORY, fields=["name", "category_name", "modified", "only_me"])
    }


class TestDefaultCategories(FrappeTestCase):
    def test_starter_categories_are_installed_once_by_the_app_hook(self):
        self.assertIn(INSTALLER, frappe.get_hooks("after_install", app_name="dinext_dms"))
        self.assertNotIn(INSTALLER, frappe.get_hooks("after_migrate", app_name="dinext_dms"))

    def test_installs_missing_names_and_preserves_existing_categories_after_language_change(self):
        initialize = frappe.get_attr(INSTALLER)
        titles = frappe.get_file_json(frappe.get_app_path("dinext_dms", "defaults", "document_categories.json"))
        language = frappe.get_system_settings("language") or "en"
        self.assertEqual(
            frappe._("Contracts and Agreements", lang="ru", context=c.CATEGORY),
            "Договоры и соглашения",
        )
        previous = _categories()
        initialize()
        seeded = _categories()

        known = {value for row in previous.values() for value in (row.name, row.category_name)}
        for title in titles:
            localized = frappe._(title, lang=language, context=c.CATEGORY)
            russian = frappe._(title, lang="ru", context=c.CATEGORY)
            if not {title, localized, russian} & known:
                self.assertIn(localized, seeded)
        self.assertEqual({name: seeded[name] for name in previous}, previous)

        get_setting = frappe.get_system_settings
        other_language = "en" if language == "ru" else "ru"
        with patch.object(frappe, "get_system_settings",
                          side_effect=lambda key: other_language if key == "language" else get_setting(key)):
            initialize()
        self.assertEqual(_categories(), seeded)
