import re

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.translate import get_translations_from_apps

TECHNICAL_NAMES = {"LM Studio", "Ollama", "OpenAI"}


class TestDmsRussianLocalization(FrappeTestCase):
    def test_visible_dms_metadata_resolves_in_russian(self):
        modules = [
            frappe.unscrub(module)
            for app in ("dinext_dms", "document_management")
            for module in frappe.local.app_modules[app]
        ]
        doctypes = frappe.get_all("DocType", {"module": ("in", modules)}, pluck="name")
        locale = get_translations_from_apps("ru")
        missing = set()

        def check(label, location):
            if label and re.search(r"[A-Za-z]", label) and label not in TECHNICAL_NAMES:
                translated = locale.get(label.strip(), "")
                if not re.search(r"[\u0400-\u04ff]", translated):
                    missing.add(f"{location}: {label}")

        for doctype in (*doctypes, "File"):
            meta = frappe.get_meta(doctype)
            if doctype != "File" and not meta.istable:
                check(doctype, doctype)
            for field in meta.fields:
                supplied = field.fieldname.startswith(("custom_dinext_", "dinext_", "custom_document_management_"))
                if field.hidden and doctype != "Document":
                    continue
                if (doctype == "File" or field.get("is_custom_field")) and not supplied:
                    continue
                location = f"{doctype}.{field.fieldname}"
                for key in ("label", "description", "placeholder"):
                    check(field.get(key), location)
                if field.fieldtype == "Select":
                    for option in (field.options or "").splitlines():
                        check(option, location)

        self.assertFalse(missing, "\n".join(sorted(missing)))

    def test_open_action_keeps_its_translation_context(self):
        self.assertEqual(frappe._("Open", lang="ru", context="DMS action"), "Открыть")
        self.assertRegex(frappe._("Version {0}", lang="ru"), r"[А-Яа-яЁё]")
        self.assertNotEqual(
            frappe._("Only a working draft can be submitted.", lang="ru"),
            "Only a working draft can be submitted.",
        )
