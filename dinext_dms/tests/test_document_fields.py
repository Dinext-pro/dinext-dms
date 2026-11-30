import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import console, constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed


class TestDocumentFields(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        self.addCleanup(frappe.set_user, "Administrator")
        frappe.set_user(AUTHOR)
        key = frappe.generate_hash(length=24)
        self.v1 = ingest(
            filename="metadata.txt", content=b"Original extracted content", operation_id=key,
            title=f"DMS Metadata {key}", company=COMPANY, category=ARCHIVE_CATEGORY, management_mode=c.ARCHIVE,
        )
        register_archive(self.v1.name, frappe.generate_hash(length=24))

    def test_description_and_manual_ocr_are_kept_on_the_working_revision(self):
        document = self.v1.document
        original = console.get_revision_fields(document, self.v1.name)
        self.assertIn("description", original["new_revision_fields"])
        self.assertIn("ocr_content", original["new_revision_fields"])
        self.assertIn("review_date", original["editable"])
        self.assertNotIn("review_date", original["new_revision_fields"])
        updated = console.edit_document(document, self.v1.name, {
            "description": "<p>Working revision description</p>", "ocr_content": "Corrected working text",
        }, expected=original["stamp"])
        self.assertNotEqual(updated["revision"], self.v1.name)
        working = console.get_revision_fields(document, updated["revision"])
        self.assertEqual(working["new_revision_fields"], [])
        self.assertEqual(console.get_revision_fields(document, self.v1.name)["new_revision_fields"], [])
        self.assertEqual(working["values"]["description"], "<p>Working revision description</p>")
        self.assertEqual(working["values"]["ocr_content"], "Corrected working text")
        sidebar = console.open_document(document, updated["revision"], sidebar=1)
        self.assertEqual(sidebar["selected_revision"], updated["revision"])
        self.assertEqual(sidebar["card_fields"], working)
        self.assertNotIn("approval_actions", sidebar["working"])

        frappe.set_user(READER)
        visible = console.get_revision_fields(document, self.v1.name)["values"]
        self.assertFalse(visible.get("description"))
        self.assertNotEqual(visible.get("ocr_content"), "Corrected working text")
        sidebar = console.open_document(document, sidebar=1)
        self.assertEqual(sidebar["selected_revision"], self.v1.name)
        self.assertEqual(sidebar["card_fields"]["values"], visible)
        with self.assertRaises(frappe.DoesNotExistError):
            console.open_document(document, updated["revision"], sidebar=1)
        with self.assertRaises(frappe.PermissionError):
            console.get_revision_fields(document, updated["revision"])
        with self.assertRaises(frappe.PermissionError):
            console.get_revision_actions(document, updated["revision"])

    def test_permission_tables_and_version_controls_are_in_the_metadata_projection(self):
        payload = console.get_revision_fields(self.v1.document, self.v1.name)
        self.assertIn("versions", payload["fields"])
        self.assertIn("roles_with_access", payload["editable"])
        self.assertIn("departments_with_access", payload["editable"])
        frappe.set_user(READER)
        payload = console.get_revision_fields(self.v1.document, self.v1.name)
        self.assertIn("roles_with_access", payload["fields"])
        self.assertNotIn("roles_with_access", payload["editable"])

    def test_edit_dates_only_updates_parent_and_rechecks_editor_rights(self):
        from dinext_dms.lifecycle import set_document_dates

        document = self.v1.document
        original = self.v1.content_fingerprint
        set_document_dates(document, "2032-03-08", "2032-02-15")
        set_document_dates(document, "", "2032-02-15")
        parent = frappe.get_doc(c.DOCUMENT, document)
        self.assertIsNone(parent.expiry_date)
        self.assertEqual(str(parent.review_date), "2032-02-15")
        self.assertFalse(parent.get(c.WORKING))
        self.assertEqual(self.v1.reload().content_fingerprint, original)
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            set_document_dates(document, "2032-01-20", "")

    def test_system_fields_and_stale_edits_are_rejected(self):
        document = self.v1.document
        payload = console.get_revision_fields(document, self.v1.name)
        with self.assertRaises(frappe.PermissionError):
            console.edit_document(document, self.v1.name, {"status": "Approved"}, expected=payload["stamp"])
        with self.assertRaises(frappe.TimestampMismatchError):
            console.edit_document(document, self.v1.name, {"description": "Changed"}, expected="expired")

    def test_category_required_field_blocks_ingestion_before_storage(self):
        from unittest.mock import patch

        category = frappe.get_doc(c.CATEGORY, ARCHIVE_CATEGORY)
        category.set("custom_dinext_field_rules", [{"fieldname": "description", "required": 1}])
        key = frappe.generate_hash(length=24)
        with patch("dinext_dms.access.frappe.get_cached_doc", wraps=frappe.get_cached_doc):
            cached = frappe.get_cached_doc
            def switched(doctype, name, *args, **kwargs):
                return category if (doctype, name) == (c.CATEGORY, category.name) else cached(doctype, name, *args, **kwargs)
            with patch("frappe.get_cached_doc", side_effect=switched), self.assertRaises(frappe.MandatoryError):
                ingest(filename="required.txt", content=b"Required description", operation_id=key,
                       title=key, company=COMPANY, category=ARCHIVE_CATEGORY, management_mode=c.ARCHIVE)
        self.assertFalse(frappe.db.exists(c.DOCUMENT, {"title": key}))
