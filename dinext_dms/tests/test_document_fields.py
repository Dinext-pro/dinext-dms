from types import SimpleNamespace
from unittest.mock import patch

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
        self.assertIn("ocr_content", original["editable"])
        self.assertNotIn("ocr_content", original["new_revision_fields"])
        self.assertIn("review_date", original["editable"])
        self.assertNotIn("review_date", original["new_revision_fields"])
        with patch("dinext_dms.ingestion.get_max_file_size", return_value=1):
            updated = console.edit_document(document, self.v1.name, {
                "description": "<p>Working revision description</p>", "ocr_content": "Corrected working text",
            }, expected=original["stamp"])
        self.assertNotEqual(updated["revision"], self.v1.name)
        self.assertEqual(frappe.db.get_value(c.REVISION, updated["revision"], "source_version_id"), self.v1.source_version_id)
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

    def test_current_edit_during_a_working_revision_preserves_both_snapshots(self):
        from dinext_dms.revisions import verify_snapshot

        document = self.v1.document
        original = console.get_revision_fields(document, self.v1.name)
        correction = console.edit_document(document, self.v1.name, {
            "description": "", "ocr_content": "First effective correction",
        }, expected=original["stamp"])
        self.assertEqual(correction["revision"], self.v1.name)
        self.assertFalse(frappe.db.get_value(c.DOCUMENT, document, c.WORKING))
        original = console.get_revision_fields(document, self.v1.name)
        updated = console.edit_document(document, self.v1.name, {
            "description": "<p>New working revision</p>", "ocr_content": "Working text",
        }, expected=original["stamp"])
        snapshot = self.v1.metadata_snapshot
        original_hash = self.v1.content_fingerprint
        effective = console.get_revision_fields(document, self.v1.name)
        self.assertIn("ocr_content", effective["editable"])
        self.assertNotIn("description", effective["editable"])
        corrected = console.edit_document(document, self.v1.name, {
            "ocr_content": "Corrected effective text",
        }, expected=effective["stamp"])
        self.assertEqual(corrected["revision"], self.v1.name)
        self.assertEqual(self.v1.reload().metadata_snapshot, snapshot)
        self.assertEqual(self.v1.content_fingerprint, original_hash)
        verify_snapshot(frappe.get_doc(c.DOCUMENT, document), self.v1)
        self.assertEqual(console.get_revision_fields(document, self.v1.name)["values"]["ocr_content"],
                         "Corrected effective text")
        self.assertEqual(console.get_revision_fields(document, updated["revision"])["values"]["ocr_content"],
                         "Working text")
        frappe.set_user(READER)
        reader = console.get_revision_fields(document, self.v1.name)
        self.assertEqual(reader["values"]["ocr_content"], "Corrected effective text")
        with self.assertRaises(frappe.PermissionError):
            console.edit_document(document, self.v1.name, {"ocr_content": "Unauthorized"}, expected=reader["stamp"])

    def test_field_version_rule_changes_future_saves_only(self):
        from frappe.custom.doctype.property_setter.property_setter import make_property_setter

        from dinext_dms.document_fields import FIELD_VERSION_RULES
        from dinext_dms.setup import configure_field_versioning

        document = self.v1.document
        frappe.set_user("Administrator")
        frappe.db.savepoint("description_on_submit")
        self.addCleanup(frappe.clear_cache, doctype=c.DOCUMENT)
        self.addCleanup(frappe.db.rollback, save_point="description_on_submit")
        make_property_setter(c.DOCUMENT, "description", "allow_on_submit", 1, "Check")
        frappe.set_user(AUTHOR)
        initial = console.get_revision_fields(document, self.v1.name)
        frappe.set_user("Administrator")
        settings = frappe.get_doc(c.SETTINGS)
        original_rules = [
            {"fieldname": row.fieldname, "mode": row.mode} for row in settings.get(FIELD_VERSION_RULES)
        ]

        def restore_rules():
            frappe.set_user("Administrator")
            settings.reload()
            settings.set(FIELD_VERSION_RULES, original_rules)
            settings.save()

        self.addCleanup(restore_rules)
        settings.set(FIELD_VERSION_RULES, [
            {"fieldname": "*", "mode": "Current Revision"},
            {"fieldname": "ocr_content", "mode": "New Revision"},
        ])
        settings.save()
        frappe.set_user(AUTHOR)
        changes = {"description": "<p>Corrected effective description</p>"}
        with self.assertRaises(frappe.TimestampMismatchError):
            console.edit_document(document, self.v1.name, changes, expected=initial["stamp"])

        effective = console.get_revision_fields(document, self.v1.name)
        self.assertNotIn("description", effective["new_revision_fields"])
        self.assertIn("title", effective["new_revision_fields"])
        self.assertIn("ocr_content", effective["new_revision_fields"])
        self.assertEqual(console.edit_document(document, self.v1.name, changes,
                                               expected=effective["stamp"])["revision"], self.v1.name)

        frappe.set_user("Administrator")
        settings.reload()
        settings.set(FIELD_VERSION_RULES, [{"fieldname": "*", "mode": "New Revision"}])
        settings.save()
        configure_field_versioning()
        configured = settings.reload().get(FIELD_VERSION_RULES)
        self.assertEqual([(row.fieldname, row.mode) for row in configured], [("*", "New Revision")])
        frappe.set_user(AUTHOR)
        effective = console.get_revision_fields(document, self.v1.name)
        self.assertEqual(effective["values"]["description"], changes["description"])
        self.assertIn("description", effective["new_revision_fields"])
        self.assertIn("ocr_content", effective["new_revision_fields"])
        updated = console.edit_document(document, self.v1.name, {"description": "<p>Versioned edit</p>"},
                                        expected=effective["stamp"])
        self.assertNotEqual(updated["revision"], self.v1.name)

    def test_withdrawn_revision_cannot_edit_document_fields(self):
        from dinext_dms.api import discard_draft

        document = self.v1.document
        source = console.get_revision_fields(document, self.v1.name)
        draft = console.edit_document(document, self.v1.name, {"description": "<p>Discard me</p>"},
                                      expected=source["stamp"])["revision"]
        discard_draft(draft)
        payload = console.get_revision_fields(document, draft)
        self.assertFalse(payload["editable"])
        for changes in ({}, {"review_date": "2032-02-15"}):
            with self.assertRaises(frappe.PermissionError):
                console.edit_document(document, draft, changes, expected=payload["stamp"])

    def test_reusing_a_historical_original_carries_only_its_ocr(self):
        from dinext_dms.api import ingest as reuse_original

        document = self.v1.document
        original = console.get_revision_fields(document, self.v1.name)
        console.edit_document(document, self.v1.name, {"ocr_content": "Historical OCR"}, expected=original["stamp"])
        corrected = console.get_revision_fields(document, self.v1.name)
        second = console.edit_document(document, self.v1.name, {
            "description": "<p>Effective description</p>", "ocr_content": "Effective OCR",
        }, expected=corrected["stamp"])["revision"]
        register_archive(second, frappe.generate_hash(length=24))
        self.assertEqual(self.v1.original_sha256, frappe.db.get_value(c.REVISION, second, "original_sha256"))

        values = console.get_creation_fields(document=document, reuse_revision=self.v1.name)["values"]
        self.assertEqual(values["ocr_content"], "Historical OCR")
        self.assertEqual(values["description"], "<p>Effective description</p>")

        operation = frappe.generate_hash(length=24)
        with patch.object(frappe.local, "request", SimpleNamespace(files={}), create=True):
            third = reuse_original(operation, self.v1.title, document=document, reuse_revision=self.v1.name)
            self.assertEqual(
                reuse_original(operation, self.v1.title, document=document, reuse_revision=self.v1.name)["name"],
                third["name"],
            )
            with self.assertRaises(frappe.ValidationError):
                reuse_original(operation, self.v1.title, document=document, reuse_revision=second)
        saved = console.get_revision_fields(document, third["name"])["values"]
        self.assertEqual(saved["ocr_content"], "Historical OCR")
        self.assertEqual(saved["description"], "<p>Effective description</p>")

    def test_reusing_ocr_from_first_terminal_revision_without_an_effective_revision(self):
        from dinext_dms.api import discard_draft, ingest as reuse_original

        first = ingest(
            filename="first.txt", content=b"First original", operation_id=frappe.generate_hash(length=24),
            title=self.v1.title + " first draft", company=COMPANY, category=ARCHIVE_CATEGORY,
            field_values={"ocr_content": "First revision OCR"},
        )
        discard_draft(first.name)
        self.assertFalse(frappe.db.get_value(c.DOCUMENT, first.document, c.EFFECTIVE))
        self.assertEqual(console.get_creation_fields(document=first.document, reuse_revision=first.name)
                         ["values"]["ocr_content"], "First revision OCR")
        with patch.object(frappe.local, "request", SimpleNamespace(files={}), create=True):
            next_revision = reuse_original(frappe.generate_hash(length=24), first.title,
                                           document=first.document, reuse_revision=first.name)
        self.assertEqual(console.get_revision_fields(first.document, next_revision["name"])
                         ["values"]["ocr_content"], "First revision OCR")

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
