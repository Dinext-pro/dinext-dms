from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, COMPANY, CONTROLLED_CATEGORY, READER, seed


def make_revision(mode=c.ARCHIVE, *, document=None, content=b"Synthetic portable DMS text", field_values=None):
    with patch("frappe.enqueue"):
        row = ingest(
            title="Native features " + frappe.generate_hash(length=8),
            operation_id=frappe.generate_hash(length=22),
            filename="native-feature.txt",
            content=content,
            field_values=field_values,
            document=document,
            company=COMPANY if not document else None,
            category=(ARCHIVE_CATEGORY if mode == c.ARCHIVE else CONTROLLED_CATEGORY) if not document else None,
            management_mode=mode if not document else None,
        )
    return row


def register(revision):
    with patch("frappe.enqueue"):
        return register_archive(revision.name, frappe.generate_hash(length=22))


class TestNativeFeatures(FrappeTestCase):
    def setUp(self):
        super().setUp()
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        self.addCleanup(frappe.set_user, "Administrator")

    def test_trash_hides_bytes_and_restores_same_revision(self):
        from dinext_dms import api, trash

        revision = make_revision()
        register(revision)
        trash.move_to_trash(revision.document)
        self.assertTrue(any(r["document"] == revision.document for r in trash.list_trashed()["items"]))
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(revision.name)
        with self.assertRaises(frappe.ValidationError):
            trash.purge(revision.document)
        trash.restore(revision.document)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, revision.document, c.EFFECTIVE), revision.name)
        self.assertEqual(api.read_revision(revision.name).data, b"Synthetic portable DMS text")

    def test_trash_blocks_pending_workflow_and_purges_only_disposable_draft(self):
        from dinext_dms import trash

        revision = make_revision(c.CONTROLLED)
        frappe.db.set_value(c.REVISION, revision.name, "workflow_state", c.PENDING)
        with self.assertRaises(frappe.ValidationError):
            trash.move_to_trash(revision.document)
        frappe.db.set_value(c.REVISION, revision.name, "workflow_state", c.DRAFT)
        trash.move_to_trash(revision.document)
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            trash.purge(revision.document)
        frappe.set_user("Administrator")
        with patch.object(type(frappe.db.after_commit), "add") as cleanup:
            trash.purge(revision.document)
            cleanup.assert_called()
        self.assertFalse(frappe.db.exists(c.DOCUMENT, revision.document))
        self.assertFalse(frappe.db.exists(c.REVISION, revision.name))

    def test_purge_retains_a_revision_with_an_attached_file(self):
        from dinext_dms import trash

        revision = make_revision()
        frappe.get_doc({
            "doctype": "File", "file_name": "synthetic-reference.txt",
            "content": b"Synthetic attachment under archive retention",
            "is_private": 1,
            "attached_to_doctype": c.REVISION, "attached_to_name": revision.name,
        }).insert()
        trash.move_to_trash(revision.document)
        with self.assertRaises(frappe.ValidationError):
            trash.purge(revision.document)
        self.assertTrue(frappe.db.exists(c.REVISION, revision.name))

    def test_processing_cannot_recreate_preview_after_purge(self):
        from dinext_dms import processing

        started = frappe._dict(ocr_status="Pending", ocr_started_at=None)
        version = frappe._dict(name="synthetic-version", file_name="test.pdf", file_checksum="original")
        with (
            patch.object(processing, "_job_fields", side_effect=[started, frappe.DoesNotExistError]),
            patch.object(processing, "version_for", return_value=version),
            patch.object(processing, "read_blob", return_value=b"original"),
            patch.object(processing, "_process_original", return_value=("text", b"preview")),
            patch.object(processing, "write_blob") as write_blob,
            patch.object(type(frappe.db._get_current_object()), "set_value"),
            patch.object(type(frappe.db._get_current_object()), "commit"),
        ):
            processing.process_version("synthetic-document", version.name)
        write_blob.assert_not_called()

    def test_ocr_completion_queues_semantic_index_for_the_effective_version_only(self):
        from dinext_dms import search

        revision = make_revision()
        register(revision)
        with patch.object(search, "index_revision", return_value=True), patch(
            "dinext_dms.semantic.enqueue_revision"
        ) as enqueue:
            self.assertFalse(search.index_processed_version(revision.document, "different-version"))
            enqueue.assert_not_called()
            self.assertTrue(search.index_processed_version(revision.document, revision.source_version_id))
            enqueue.assert_called_once_with(revision.name)
