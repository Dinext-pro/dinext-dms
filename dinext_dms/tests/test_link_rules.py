from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import api, constants as c, link_rules
from dinext_dms.access import check_target
from dinext_dms.ingestion import ingest
from dinext_dms.link_permissions import search_link
from dinext_dms.target_picker import search_records, search_types
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed


class TestLinkRules(FrappeTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(frappe.set_user, "Administrator")
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        self.target = frappe.get_doc({
            "doctype": "Note", "title": "Synthetic DMS link " + frappe.generate_hash(length=10),
            "content": "Synthetic record", "public": 0,
        }).insert()
        for user in (AUTHOR, READER):
            frappe.share.add("Note", self.target.name, user, read=1)

    def _ingest(self, **context):
        with patch("frappe.enqueue"):
            return ingest(
                title="Synthetic DMS reference", operation_id=frappe.generate_hash(length=24),
                filename="reference.txt", content=b"Synthetic attachment", company=COMPANY,
                category=ARCHIVE_CATEGORY, management_mode=c.ARCHIVE, **context,
            )

    def test_new_target_type_uses_frappe_access(self):
        self.assertIsNotNone(check_target("Note", self.target.name, user="Administrator"))
        self.assertIsNotNone(check_target("Note", self.target.name, user=AUTHOR))
        self.assertIsNone(check_target("Note", self.target.name, user=AUTHOR, permission="write"))
        self.assertIsNone(check_target("Note", self.target.name, user=AUTHOR, creation="2000-01-01"))

    def test_editor_can_bind_read_only_record_without_resaving_it(self):
        modified = frappe.db.get_value("Note", self.target.name, "modified")
        frappe.set_user(AUTHOR)
        revision = self._ingest(primary_doctype="Note", primary_name=self.target.name)
        reference = api.link(revision.document, "Note", self.target.name, revision=revision.name)
        self.assertTrue(frappe.db.exists(c.REFERENCE, reference["name"]))
        self.assertEqual(frappe.db.get_value("Note", self.target.name, "modified"), modified)

    def test_rules_prefer_type_then_general_then_read_default(self):
        settings = frappe.get_doc(c.SETTINGS)
        self.assertIsNone(link_rules.rule_for("Note"))
        general = settings.append(c.LINK_RULES, {"required_permission": "Write"})
        exact = settings.append(c.LINK_RULES, {"target_doctype": "Note", "required_permission": "Read"})
        with patch("dinext_dms.link_rules.frappe.get_cached_doc", return_value=settings):
            self.assertIs(link_rules.rule_for("Note"), exact)
            self.assertIs(link_rules.rule_for("Task"), general)
        link_rules.validate_settings(settings)
        settings.append(c.LINK_RULES, {"target_doctype": "Note", "required_permission": "Write"})
        with self.assertRaises(frappe.ValidationError):
            link_rules.validate_settings(settings)

    def test_rules_only_apply_to_new_links_and_current_read_access_still_applies(self):
        frappe.set_user(AUTHOR)
        revision = self._ingest(primary_doctype="Note", primary_name=self.target.name)
        existing = api.link(revision.document, "Note", self.target.name, revision=revision.name)
        frappe.set_user("Administrator")
        frappe.db.set_value("Note", self.target.name, "docstatus", 1)
        frappe.set_user(AUTHOR)
        rule = frappe._dict(required_permission="Write", block_if_submitted=1)
        with patch.object(link_rules, "rule_for", return_value=rule):
            self.assertEqual(api.link(revision.document, "Note", self.target.name, revision=revision.name), existing)
            self.assertTrue(api.get_document(revision.document)["references"])
            with self.assertRaises(frappe.PermissionError):
                api.link(revision.document, "Note", self.target.name)
        frappe.set_user("Administrator")
        frappe.share.remove("Note", self.target.name, AUTHOR)
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.PermissionError):
            api.get_document(revision.document)

    def test_live_rules_block_new_bindings_on_write_and_submitted(self):
        frappe.set_user(AUTHOR)
        for required_permission, submitted, should_block in (
            ("Read", 0, False), ("Write", 0, True), ("Read", 1, True),
        ):
            rule = frappe._dict(required_permission=required_permission, block_if_submitted=submitted)
            frappe.db.set_value("Note", self.target.name, "docstatus", submitted)
            with patch.object(link_rules, "rule_for", return_value=rule):
                target = link_rules.check_link_target("Note", self.target.name, user=AUTHOR)
                self.assertEqual(target is None, should_block)

    def test_target_picker_returns_installed_types_and_applies_record_policy(self):
        frappe.set_user(AUTHOR)
        self.assertIn(("Note",), search_types("DocType", "Note", "name", 0, 10))
        suggestions = search_link("DocType", "Note", query="dinext_dms.target_picker.search_types")
        self.assertIn("Note", {row["value"] for row in suggestions})
        self.assertNotIn(("DocField",), search_types("DocType", "DocField", "name", 0, 10))
        request = ("Note", self.target.name, "name", 0, 10)
        self.assertTrue(any(row[0] == self.target.name for row in search_records(*request)))
        rule = frappe._dict(required_permission="Write", block_if_submitted=0)
        with patch.object(link_rules, "rule_for", return_value=rule):
            self.assertEqual(search_records(*request), [])
            self.assertTrue(any(row[0] == self.target.name for row in search_records(*request, {"purpose": "read"})))

    def test_single_uses_canonical_name_and_type_creation(self):
        target = check_target("System Settings", "System Settings", user="Administrator")
        self.assertIsNotNone(target)
        self.assertIsNone(check_target("System Settings", "arbitrary-name", user="Administrator"))
        self.assertIsNotNone(check_target(
            "System Settings", "System Settings", user="Administrator", creation=target.meta.creation,
        ))

    def test_reader_cannot_add_reference(self):
        revision = self._ingest()
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            api.link(revision.document, "Note", self.target.name)
