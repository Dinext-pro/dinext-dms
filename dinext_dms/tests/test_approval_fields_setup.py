import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from dinext_dms import access, setup


class TestApprovalFieldsSetup(TestCase):
    def test_installer_registers_disabled_settings_and_native_approver_lists(self):
        class MetadataRegistered(Exception):
            pass

        with (
            patch.object(setup, "frappe"),
            patch.object(access, "require_no_protected_shares"),
            patch.object(setup, "create_custom_fields", side_effect=MetadataRegistered) as register,
            self.assertRaises(MetadataRegistered),
        ):
            setup.configure()

        fields = {
            doctype: {field["fieldname"]: field for field in definitions}
            for doctype, definitions in register.call_args.args[0].items()
        }
        settings = fields["Document Management Settings"]["custom_dinext_document_approvers"]
        self.assertEqual((settings["fieldtype"], str(settings["default"])), ("Check", "0"))
        self.assertEqual(settings["label"], "Assign Approvers per Document")
        self.assertFalse(settings["hidden"] or settings["read_only"])
        category = fields["Document Category"]["custom_dinext_approver_policy"]
        self.assertEqual(category["options"].splitlines(), ["Inherit", "Enabled", "Disabled"])
        self.assertEqual(category["default"], "Inherit")
        self.assertEqual(category["label"], "Document Approver Selection")
        self.assertFalse(category["hidden"] or category["read_only"])
        document = fields["Document"]
        tab = document["custom_dinext_approvers_tab"]
        self.assertEqual((tab["fieldtype"], tab["insert_after"], tab["label"]), ("Tab Break", "ocr_content", "Workflow"))
        after = tab["fieldname"]
        for name in ("review_requested", "ack_requested"):
            self.assertEqual(document[name]["fieldtype"], "Check")
            self.assertEqual(document[name]["insert_after"], after)
            self.assertTrue(document[name]["is_virtual"])
            after = name
        section = document["custom_dinext_approvers_section"]
        self.assertEqual(section["fieldtype"], "Section Break")
        self.assertEqual(section["insert_after"], after)
        self.assertEqual(section["depends_on"], "eval:doc.__dinext_approver_selection_enabled")
        after = section["fieldname"]
        for fieldname, child in (
            ("custom_dinext_approval_users", "User Group Member"),
            ("custom_dinext_approval_groups", "Dinext DMS Approval Group"),
            ("custom_dinext_approval_departments", "Document Department Access"),
        ):
            with self.subTest(fieldname=fieldname):
                field = document[fieldname]
                self.assertEqual(
                    (field["fieldtype"], field["options"], field["insert_after"], field["no_copy"]),
                    ("Table MultiSelect", child, after, 1),
                )
                self.assertFalse(field["hidden"] or field["read_only"])
            after = fieldname


    def test_revision_uses_protected_standard_user_group_members(self):
        doctypes = Path(setup.__file__).parent / "dinext_dms" / "doctype"
        revision_file = doctypes / "dinext_document_revision" / "dinext_document_revision.json"
        revision = json.loads(revision_file.read_text(encoding="utf-8"))
        self.assertIn("assigned_approvers", revision["field_order"])
        field = next(field for field in revision["fields"] if field["fieldname"] == "assigned_approvers")
        self.assertEqual((field.get("fieldtype"), field.get("options")), ("Table", "User Group Member"))
        self.assertEqual(field["permlevel"], 1)
        self.assertTrue(all(field.get(flag) for flag in ("hidden", "read_only", "no_copy")))
        self.assertFalse(field.get("allow_on_submit"))
