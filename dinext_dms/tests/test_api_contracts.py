from inspect import unwrap
from types import SimpleNamespace
from typing import get_args, get_type_hints
from unittest import TestCase
from unittest.mock import patch

import frappe

from typing_extensions import is_typeddict

from dinext_dms import attachments, console, folders, sharing


class TestApiContracts(TestCase):
    def test_structured_responses_describe_their_required_keys(self):
        responses = (
            (folders.manage_folder, False, {"name", "parent"}),
            (console.get_revision_actions, True, {
                "action", "next_state", "label", "decision", "task_name", "transition_uuid", "comment_is_required",
            }),
            (console.get_revision_fields, False, {
                "fields", "values", "editable", "workflow_diagram_available",
            }),
            (sharing.create_share_link, False, {"name", "url", "expires_at", "max_views", "has_passcode"}),
            (attachments.candidates, False, {"items", "next"}),
            (attachments.register_selected, False, {"items"}),
        )

        for endpoint, is_list, required in responses:
            with self.subTest(endpoint=endpoint.__name__):
                response = get_type_hints(unwrap(endpoint)).get("return")
                if is_list:
                    response, = get_args(response) or (None,)
                self.assertTrue(is_typeddict(response), f"{endpoint.__name__} must describe its response fields")
                self.assertTrue(required.issubset(response.__required_keys__))

    def test_folder_operation_declares_optional_and_closed_input_fields(self):
        from dinext_dms.models import ManageFolderFormInput

        self.assertEqual(ManageFolderFormInput.__required_keys__, {"operation"})
        self.assertEqual(ManageFolderFormInput.__optional_keys__, {"folder", "parent", "title", "is_private", "is_dms", "access"})
        hints = get_type_hints(ManageFolderFormInput)
        self.assertEqual(set(get_args(hints["operation"])), {"create", "move", "update", "delete"})



class TestFolderOptionInputs(TestCase):
    def setUp(self):
        self.source = "Home/Source"
        self.target = "Home/Target"
        tree = SimpleNamespace(
            visible={
                self.source: SimpleNamespace(file_name="Source"),
                self.target: SimpleNamespace(file_name="Target"),
            },
            permissions=lambda name: {"move": name == self.source},
            descendants=lambda name: set(),
            can_write=lambda name: name == self.target,
            policy=SimpleNamespace(resolve=lambda name: name),
            safe_reference=lambda name: name,
        )
        db = SimpleNamespace(exists=lambda doctype, name: (doctype, name) == ("DocType", "File"))
        if not hasattr(frappe.local, "flags"):
            frappe.local.flags = frappe._dict()
            self.addCleanup(delattr, frappe.local, "flags")
        for override in (
            patch.dict(frappe.local.flags, in_test=True, mute_messages=True),
            patch.object(frappe, "db", db),
            patch.object(folders, "_require_console"),
            patch.object(folders, "_", side_effect=lambda message: message),
            patch.object(folders, "FolderTree", return_value=tree),
        ):
            override.start()
            self.addCleanup(override.stop)

    def test_folder_options_accept_frappe_form_strings_and_direct_arguments(self):
        expected = [(self.target, "Target")]
        self.assertEqual(
            folders.get_folder_options("File", "", "name", 0, 20, {"move_folder": self.source}),
            expected,
        )
        self.assertEqual(
            frappe.call(
                folders.get_folder_options, doctype="File", txt="", searchfield="name", start="0", page_len="20",
                filters='{"move_folder":"Home/Source"}',
            ),
            expected,
        )

    def test_malformed_source_folder_uses_the_existing_permission_error(self):
        for invalid in ([], [self.source]):
            with self.subTest(invalid=invalid), self.assertRaises(frappe.PermissionError):
                folders.get_folder_options("File", "", "name", 0, 20, {"move_folder": invalid})
