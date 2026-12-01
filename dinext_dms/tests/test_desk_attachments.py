from unittest.mock import patch

import frappe
from frappe.desk.form.load import get_attachments
from frappe.tests.utils import FrappeTestCase
from frappe.utils.file_manager import save_file

from dinext_dms import api, attachments, catalog, desk_attachments, document_desk
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed, seed_attachment_project


class TestDeskAttachments(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        self.project = seed_attachment_project("DMS Desk Attachments " + frappe.generate_hash(length=12))
        frappe.share.add("Project", self.project, READER, read=1)
        self.source = save_file("desk-source.txt", b"Original File on a synthetic project", "Project", self.project,
                                is_private=1)
        self.other = save_file("desk-unrelated.txt", b"Ordinary File", "Project", self.project, is_private=1)

    def tearDown(self):
        frappe.set_user("Administrator")

    def _new(self, document=None, project=None):
        values = {"document": document} if document else {
            "company": COMPANY, "category": ARCHIVE_CATEGORY, "management_mode": c.ARCHIVE,
            "primary_doctype": "Project" if project else None, "primary_name": project,
        }
        return ingest(title="DMS Desk Attachments " + frappe.generate_hash(length=10),
                      filename="desk-document.txt", content=b"Synthetic revision",
                      operation_id=frappe.generate_hash(length=24), **values)

    def _register_source(self):
        row = next(item for item in attachments.candidates("Project", {"record": self.project})["items"]
                   if item["file"] == self.source.name)
        return attachments._register_one("Project", {"file": row["file"], "selection": row["selection"]},
                                         COMPANY, ARCHIVE_CATEGORY)

    def _context(self):
        return desk_attachments.context("Project", self.project, get_attachments("Project", self.project))

    def test_registered_file_opens_the_original_revision_and_keeps_the_native_file(self):
        frappe.set_user(AUTHOR)
        registered = self._register_source()
        draft = self._new(document=registered["document"])
        frappe.set_user(READER)
        resolved = desk_attachments.resolve_file(self.source.name)
        self.assertEqual(resolved, {"document": registered["document"], "revision": registered["revision"]})
        self.assertIsNone(desk_attachments.resolve_file(self.other.name))
        document_desk.get_docinfo(doctype="Project", name=self.project)
        info = frappe.response["docinfo"]
        self.assertCountEqual([file.name for file in info.attachments], [self.source.name, self.other.name])
        item, = info.dms_attachments["items"]
        self.assertEqual(item["revision"], registered["revision"])
        self.assertNotIn(draft.name, frappe.as_json(info.dms_attachments))
        self.assertFalse(item["can_detach"])
        result = api.read_revision(registered["revision"], "inline")
        self.assertEqual(result.get_data(), b"Original File on a synthetic project")
        self.assertEqual(result.headers["Cache-Control"], "private, no-store")
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(draft.name, "inline")

    def test_attachment_commands_respect_record_write_and_preserve_origin(self):
        frappe.set_user(AUTHOR)
        registered = self._register_source()
        document = registered["document"]
        self.assertTrue(self._context()["items"][0]["can_detach"])
        desk_attachments.detach("Project", self.project, document)
        self.assertEqual(self._context()["items"], [])
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, document, c.TARGET_NAME), self.project)
        self.assertTrue(frappe.db.exists("File", self.source.name))
        desk_attachments.attach("Project", self.project, document)
        self.assertEqual([item["document"] for item in self._context()["items"]], [document])
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            desk_attachments.detach("Project", self.project, document)
        with self.assertRaises(frappe.PermissionError):
            desk_attachments.attach("Project", self.project, document)
        frappe.set_user("Administrator")
        frappe.share.remove("Project", self.project, AUTHOR)
        frappe.share.add("Project", self.project, AUTHOR, read=1)
        frappe.set_user(AUTHOR)
        self.assertFalse(self._context()["items"][0]["can_detach"])
        with self.assertRaises(frappe.PermissionError):
            desk_attachments.detach("Project", self.project, document)

    def test_file_reference_and_pinned_access_are_resolved_for_the_business_record(self):
        frappe.set_user(AUTHOR)
        first = self._new()
        register_archive(first.name, frappe.generate_hash(length=24))
        draft = self._new(document=first.document)
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value={"Project", "File"}):
            catalog.link(first.document, "File", self.source.name, revision=draft.name)
        self.assertEqual(desk_attachments.resolve_file(self.source.name)["revision"], draft.name)
        self.assertEqual(self._context()["items"][0]["revision"], draft.name)
        self.assertEqual(catalog.list_documents(scope="related", target_doctype="Project",
                                               target_name=self.project)["items"][0]["name"], draft.name)
        frappe.set_user(READER)
        self.assertIsNone(desk_attachments.resolve_file(self.source.name))
        self.assertIsNone(self._context())

    def test_type_filter_keeps_existing_attachments_and_blocks_new_file_contexts(self):
        frappe.set_user(AUTHOR)
        registered = self._register_source()
        other = self._new()
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value={"File"}):
            affected = self._context()
            self.assertEqual([item["document"] for item in affected["items"]], [registered["document"]])
            self.assertTrue(affected["items"][0]["can_detach"])
            self.assertFalse(affected["can_attach"])
            self.assertFalse(affected["can_create"])
            with self.assertRaises(frappe.PermissionError):
                attachments.candidates("Project", {"record": self.project})
            with self.assertRaises(frappe.PermissionError):
                catalog.link(other.document, "File", self.source.name)
            desk_attachments.detach("Project", self.project, registered["document"])
            with self.assertRaises(frappe.PermissionError):
                desk_attachments.attach("Project", self.project, registered["document"])

        frappe.set_user("Administrator")
        note = frappe.get_doc({"doctype": "Note", "title": "Synthetic file move", "content": "Attachment test"}).insert()
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value={"Project", "File"}):
            mapped = frappe.get_doc("File", self.source.name)
            mapped.update({"attached_to_doctype": "Note", "attached_to_name": note.name})
            with self.assertRaises(frappe.PermissionError):
                mapped.save()
            self.assertEqual(frappe.db.get_value("File", mapped.name, "attached_to_name"), self.project)
            ordinary = frappe.get_doc("File", self.other.name)
            ordinary.update({"attached_to_doctype": "Note", "attached_to_name": note.name})
            ordinary.save()
            self.assertEqual(frappe.db.get_value("File", ordinary.name, "attached_to_name"), note.name)

    def test_native_document_file_cannot_move_to_an_excluded_type(self):
        native = frappe.get_doc({"doctype": c.DOCUMENT, "title": "Synthetic native attachment"}).insert()
        file = save_file("native-file.txt", b"Synthetic standalone original", c.DOCUMENT, native.name, is_private=1)
        note = frappe.get_doc({
            "doctype": "Note", "title": "Synthetic destination", "content": "Attachment test",
        }).insert()
        file.update({"attached_to_doctype": "Note", "attached_to_name": note.name})
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value={"Project"}):
            with self.assertRaises(frappe.PermissionError):
                file.save()
        self.assertEqual(frappe.db.get_value("File", file.name, "attached_to_name"), native.name)

    def test_file_identity_and_target_access_are_rechecked(self):
        frappe.set_user(AUTHOR)
        registered = self._register_source()
        frappe.set_user("Administrator")
        frappe.db.set_value("File", self.source.name, "creation", "2020-01-01 00:00:00")
        frappe.set_user(AUTHOR)
        self.assertIsNone(desk_attachments.resolve_file(self.source.name))
        self.assertEqual(self._context()["items"], [])
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(registered["revision"], "inline")
        frappe.set_user("Administrator")
        frappe.share.remove("Project", self.project, AUTHOR)
        frappe.set_user(AUTHOR)
        self.assertIsNone(self._context())
