from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate
from frappe.utils.file_manager import save_file

from dinext_dms import api, attachments, catalog, console
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed, seed_attachment_project


class TestAttachmentRegistration(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        self.project = seed_attachment_project(f"DMS attachment {frappe.generate_hash(length=10)}")
        self.content = "Акт обследования. Заказ 4712. Срок 30 ноября.".encode()
        self.file = save_file("acceptance-act.txt", self.content, "Project", self.project, is_private=1)

    def tearDown(self):
        frappe.set_user("Administrator")

    def candidates(self, **filters):
        return attachments.candidates("Project", {"record": self.project, **filters})["items"]

    def entry(self):
        row = next(row for row in self.candidates() if row["file"] == self.file.name)
        return {key: row[key] for key in ("file", "selection")}

    def register(self, entry):
        return attachments._register_one("Project", entry, COMPANY, ARCHIVE_CATEGORY)

    def test_applicable_filters_and_read_only_preview(self):
        frappe.set_user(AUTHOR)
        self.assertIn("project", {row["key"] for row in attachments.options("Project")["extra_filters"]})
        self.assertIn("project", {row["key"] for row in attachments.options("Task")["extra_filters"]})
        self.assertNotIn("project", {row["key"] for row in attachments.options("Customer")["extra_filters"]})
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value={"Project", "Note"}):
            self.assertEqual(attachments.options("Note")["extra_filters"], [])
        self.assertEqual(self.candidates(project="unrelated project"), [])
        self.assertEqual(self.candidates(format="pdf"), [])
        self.assertEqual(self.candidates(to_date="2000-01-01"), [])
        day = getdate(self.file.creation).isoformat()
        results = self.candidates(
            search="acceptance", project=self.project, format="txt", from_date=day, to_date=day
        )
        self.assertEqual([row["file"] for row in results], [self.file.name])
        self.assertTrue(results[0]["can_select"])
        response = attachments.preview(**self.entry())
        self.assertEqual(response.get_data(), self.content)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertFalse(frappe.db.exists(c.DOCUMENT, {c.TARGET_NAME: self.project}))

    def test_selection_is_checked_again_after_permissions_change(self):
        frappe.set_user(AUTHOR)
        selection = self.entry()
        frappe.set_user("Administrator")
        frappe.share.remove("Project", self.project, AUTHOR)
        frappe.set_user(AUTHOR)
        self.assertEqual(self.candidates(), [])
        with self.assertRaises(frappe.PermissionError):
            attachments.preview(**selection)
        with self.assertRaises(frappe.PermissionError):
            self.register(selection)
        self.assertFalse(frappe.db.exists(c.DOCUMENT, {c.TARGET_NAME: self.project}))

    def test_register_selected_preserves_ids_when_the_same_files_are_retried(self):
        second = save_file("inspection-addendum.txt", b"Accessible addendum", "Project", self.project, is_private=1)
        frappe.set_user(AUTHOR)
        self.assertIn(ARCHIVE_CATEGORY, attachments.options("Project")["categories"])
        rows = self.candidates()
        entries = [{key: row[key] for key in ("file", "selection")} for row in rows]
        self.assertEqual({entry["file"] for entry in entries}, {self.file.name, second.name})
        for source in ("", "Has Role", "Missing DMS Attachment Source"):
            with self.subTest(source=source), self.assertRaises(frappe.ValidationError):
                attachments.register_selected(source, entries, COMPANY, ARCHIVE_CATEGORY)

        # Keep the isolated test transaction alive across the endpoint's per-file transaction boundaries.
        database = type(frappe.db._get_current_object())
        with patch.object(database, "commit"), patch.object(database, "rollback"):
            added = attachments.register_selected("Project", entries, COMPANY, ARCHIVE_CATEGORY)["items"]
            repeated = attachments.register_selected("Project", entries, COMPANY, ARCHIVE_CATEGORY)["items"]
            self.assertEqual([item["status"] for item in added], ["added", "added"])
            self.assertEqual([item["status"] for item in repeated], ["skipped", "skipped"])
            identities = [(item["file"], item["document"], item["revision"]) for item in added]
            self.assertEqual(len({document for _, document, _ in identities}), 2)
            self.assertEqual(identities, [(item["file"], item["document"], item["revision"]) for item in repeated])

            frappe.set_user("Administrator")
            frappe.share.remove("Project", self.project, AUTHOR)
            frappe.set_user(AUTHOR)
            denied = attachments.register_selected("Project", entries, COMPANY, ARCHIVE_CATEGORY)["items"]
            for item in denied:
                self.assertEqual(item["status"], "error")
                self.assertNotIn("document", item)
                self.assertNotIn("revision", item)

        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            attachments.register_selected("Project", entries, COMPANY, ARCHIVE_CATEGORY)

    def test_changed_source_requires_a_new_selection(self):
        frappe.set_user(AUTHOR)
        selection = self.entry()
        frappe.db.set_value("File", self.file.name, "file_name", "renamed-act.txt")
        with self.assertRaises(frappe.ValidationError):
            self.register(selection)
        self.assertFalse(frappe.db.exists(c.DOCUMENT, {c.TARGET_NAME: self.project}))

    def test_registration_pins_original_and_preserves_live_access(self):
        from dinext_dms.document_desk import form_document, list_rows

        frappe.set_user(AUTHOR)
        selection = self.entry()
        result = self.register(selection)
        self.assertEqual(result["status"], "added")
        repeat = self.register(selection)
        self.assertEqual((repeat["status"], repeat["document"]), ("skipped", result["document"]))
        self.assertEqual(self.candidates()[0]["state"], "registered")
        original = frappe.get_doc("File", self.file.name)
        self.assertEqual(Path(original.get_full_path()).read_bytes(), self.content)
        self.assertEqual((original.is_private, original.attached_to_name), (1, self.project))
        revision = frappe.get_doc(c.REVISION, result["revision"])
        self.assertEqual(revision.workflow_state, c.SUBMITTED)
        self.assertNotEqual(revision.original_file, original.name)
        self.assertEqual(
            catalog.detail(result["document"])["primary_context"],
            {"doctype": "Project", "name": self.project},
        )
        successor = ingest(
            document=result["document"],
            title="Inspection addendum",
            filename="addendum.txt",
            content=b"Second revision",
            operation_id=frappe.generate_hash(length=25),
        )
        register_archive(successor.name, frappe.generate_hash(length=25))

        frappe.set_user("Administrator")
        frappe.share.add("Project", self.project, READER, read=1)
        frappe.set_user(READER)
        self.assertEqual(api.read_revision(revision.name).get_data(), self.content)
        self.assertEqual(api.read_revision(successor.name).get_data(), b"Second revision")
        self.assertEqual(form_document(result["document"])[0].name, result["document"])
        self.assertEqual(list_rows(["name"], {"name": result["document"]})[1], 1)
        frappe.set_user("Administrator")
        frappe.share.remove("Project", self.project, READER)
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(revision.name)
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(successor.name)
        with self.assertRaises(frappe.DoesNotExistError):
            form_document(result["document"])
        self.assertEqual(list_rows(["name"], {"name": result["document"]})[1], 0)

        frappe.set_user("Administrator")
        moved_to = seed_attachment_project(f"DMS moved attachment {frappe.generate_hash(length=10)}")
        frappe.db.set_value("File", original.name, "attached_to_name", moved_to)
        with self.assertRaises(frappe.PermissionError):
            catalog.detail(result["document"])
        with self.assertRaises(frappe.DoesNotExistError):
            console.get_document(result["document"])
        self.assertTrue(frappe.db.exists(c.REVISION, revision.name))

    def test_public_attachment_still_requires_business_record_access(self):
        self.file = save_file("public-inspection.txt", self.content, "Project", self.project, is_private=0)
        frappe.set_user(AUTHOR)
        result = self.register(self.entry())
        self.assertEqual(result["status"], "added")
        original = frappe.get_doc("File", self.file.name)
        self.assertEqual(Path(original.get_full_path()).read_bytes(), self.content)
        self.assertTrue(original.is_private)
        self.assertTrue(original.file_url.startswith("/private/files/"))
        self.assertFalse(Path(self.file.get_full_path()).exists())

        frappe.set_user("Administrator")
        frappe.share.remove("Project", self.project, AUTHOR)
        frappe.set_user(AUTHOR)
        self.assertEqual(self.candidates(), [])
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(result["revision"])

    def test_shared_public_original_cannot_be_registered(self):
        token = frappe.generate_hash(length=12)
        content = token.encode()
        self.file = save_file(f"shared-{token}.txt", content, "Project", self.project, is_private=0)
        other = seed_attachment_project(f"DMS shared attachment {token}", unique_name=True)
        alias = save_file(f"shared-{token}.txt", content, "Project", other, is_private=0)
        self.assertEqual(alias.file_url, self.file.file_url)
        self.assertNotEqual(alias.name, self.file.name)
        frappe.set_user(AUTHOR)
        with self.assertRaisesRegex(frappe.ValidationError, "shared by other records"):
            self.register(self.entry())
        self.file.reload()
        self.assertFalse(self.file.is_private)
        self.assertEqual(Path(self.file.get_full_path()).read_bytes(), content)
        self.assertFalse(frappe.db.exists(c.DOCUMENT, {c.TARGET_NAME: self.project}))

    def test_legacy_registration_resolves_to_same_attachment(self):
        from dinext_dms import migration

        legacy = migration.migrate_selected([self.file.name], ARCHIVE_CATEGORY, COMPANY, dry_run=False)[0]
        frappe.db.set_value(c.REVISION, legacy["revision"], "source_attachment_key", None)
        frappe.set_user(AUTHOR)
        self.assertEqual(self.candidates()[0]["state"], "registered")
        repeated = self.register(self.entry())
        self.assertEqual((repeated["status"], repeated["document"]), ("skipped", legacy["document"]))
