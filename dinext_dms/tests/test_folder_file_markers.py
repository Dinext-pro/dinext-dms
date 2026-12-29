import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils.file_manager import save_file

from dinext_dms import attachments, catalog, constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, COMPANY, READER, seed, seed_attachment_project

IS_DMS = "custom_dinext_is_dms"


def marker(file):
    return frappe.db.get_value("File", file.name, IS_DMS)


class TestFileMarkerSetup(FrappeTestCase):
    def test_folder_owner_can_set_the_file_marker(self):
        folder = frappe.get_doc({
            "doctype": "File", "file_name": "DMS marker " + frappe.generate_hash(length=12),
            "is_folder": 1, "folder": "Home", IS_DMS: 1,
        }).insert()
        self.assertEqual(frappe.get_doc("File", folder.name).get(IS_DMS), 1)
        folder.set(IS_DMS, 0)
        folder.save()
        self.assertEqual(frappe.get_doc("File", folder.name).get(IS_DMS), 0)

    def test_native_version_uses_its_matching_original_or_preview(self):
        # Managed archives predating separate blob storage can contain native child versions.
        parent = frappe.get_doc({"doctype": c.DOCUMENT, "title": "Synthetic native version marker",
                                 c.OWNER_FIELD: c.PROVIDER})
        parent.name = "DMS-marker-" + frappe.generate_hash(length=12)
        parent.db_insert()
        version = parent.append("versions", {})
        version.db_insert()
        unique = frappe.generate_hash(length=12)
        file = save_file("marker-" + unique + ".txt", unique.encode(), "Document Version", version.name, is_private=1)
        self.assertEqual(marker(file), 0)
        version.db_set({"attachment": file.file_url, "preview_attachment": file.file_url})
        self.assertEqual(marker(file), 1)
        version.db_set("attachment", None)
        self.assertEqual(marker(file), 1)
        version.db_set("preview_attachment", None)
        self.assertEqual(marker(file), 0)


class TestFileMarkers(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        self.project = seed_attachment_project("DMS file markers " + frappe.generate_hash(length=12), unique_name=True)
        self.source = self.attachment("Project", self.project)

    def tearDown(self):
        frappe.set_user("Administrator")
        frappe.db.rollback()

    def attachment(self, doctype, name):
        unique = frappe.generate_hash(length=16)
        return save_file("marker-" + unique + ".txt", unique.encode(), doctype, name, is_private=1)

    def draft(self, **fields):
        return ingest(filename="marker-test.txt", content=b"DMS folder marker test",
                      title="Synthetic file markers", company=COMPANY, category=ARCHIVE_CATEGORY,
                      operation_id=frappe.generate_hash(length=16), **fields)

    def test_context_links_and_standalone_files_cannot_set_the_marker(self):
        revision = self.draft(primary_doctype="Project", primary_name=self.project)
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value={"Project", "File"}):
            catalog.link(revision.document, "File", self.source.name, revision=revision.name)
        self.source.set(IS_DMS, 1)
        self.source.save()
        self.assertEqual(marker(self.source), 0)
        standalone = frappe.get_doc({"doctype": c.DOCUMENT, "title": "Synthetic native file marker"}).insert()
        ordinary = self.attachment(c.DOCUMENT, standalone.name)
        ordinary.db_set(IS_DMS, 1)
        self.assertEqual(marker(ordinary), 0)

    def test_direct_attachments_cannot_be_reassigned_outside_dms(self):
        revision = self.draft()
        file = self.attachment(c.REVISION, revision.name)
        self.assertEqual(marker(file), 1)
        file.db_set(IS_DMS, 0)
        self.assertEqual(marker(file), 1)
        with self.assertRaises(frappe.PermissionError):
            file.db_set({"attached_to_doctype": None, "attached_to_name": None})
        file.reload()
        self.assertEqual(marker(file), 1)

    def test_protected_versions_reject_native_frappe_file_attachments(self):
        revision = self.draft()
        with self.assertRaises(frappe.PermissionError):
            frappe.get_doc({
                "doctype": "File", "file_name": "synthetic-marker.txt",
                "file_url": "https://example.test/synthetic-marker.txt",
                "attached_to_doctype": c.VERSION, "attached_to_name": revision.source_version_id,
            }).insert()

    def test_registration_marks_only_the_original_file_and_checks_its_current_source(self):
        other = self.attachment("Project", self.project)
        candidate = next(row for row in attachments.candidates("Project", {"record": self.project})["items"]
                         if row["file"] == self.source.name)
        result = attachments._register_one("Project", candidate, COMPANY, ARCHIVE_CATEGORY)
        self.assertEqual(result["status"], "added")
        self.assertEqual(marker(self.source), 1)
        self.assertEqual(marker(other), 0)
        self.source.reload()
        with self.assertRaises(frappe.PermissionError):
            self.source.db_set({"attached_to_doctype": None, "attached_to_name": None})
        self.source.reload()
        self.assertEqual(marker(self.source), 1)

        # Older imports only retained immutable provenance. A reused name with a different
        # creation time does not represent the imported File.
        revision = frappe.get_doc(c.REVISION, result["revision"])
        evidence = json.loads(revision.source_evidence)
        frappe.db.set_value(c.REVISION, revision.name,
                            {"source_attachment_key": None, "source_evidence": json.dumps(evidence)})
        self.source.db_set(IS_DMS, 0)
        self.assertEqual(marker(self.source), 1)
        evidence["creation"] = "2000-01-01 00:00:00"
        frappe.db.set_value(c.REVISION, revision.name, "source_evidence", json.dumps(evidence))
        self.source.reload()
        self.assertFalse(self.source.has_permission("read"))
        from dinext_dms.file_markers import reconcile

        reconcile(dry_run=False, file_names=[self.source.name])
        self.assertEqual(marker(self.source), 0)

    def test_legacy_files_preview_apply_and_repeat(self):
        revision = self.draft()
        unrelated = self.attachment("Project", self.project)
        folder = frappe.get_doc({
            "doctype": "File", "file_name": "DMS reconciliation " + frappe.generate_hash(length=12),
            "is_folder": 1, "folder": "Home", IS_DMS: 1,
        }).insert()
        # Storage predating file markers can contain direct Document attachments.
        frappe.db.set_value("File", self.source.name,
                            {"attached_to_doctype": c.DOCUMENT, "attached_to_name": revision.document, IS_DMS: 0})
        frappe.db.set_value("File", unrelated.name, IS_DMS, 1)
        from dinext_dms.file_markers import reconcile

        files = [self.source.name, unrelated.name, folder.name]
        preview = reconcile(file_names=files)
        self.assertEqual((preview["checked"], preview["to_mark"], preview["to_clear"]), (2, 1, 1))
        self.assertEqual((marker(self.source), marker(unrelated), marker(folder)), (0, 1, 1))
        reconcile(dry_run=False, file_names=files)
        self.assertEqual((marker(self.source), marker(unrelated), marker(folder)), (1, 0, 1))
        repeat = reconcile(dry_run=False, file_names=files)
        self.assertEqual((repeat["to_mark"], repeat["to_clear"]), (0, 0))
        frappe.set_user(READER)
        # Frappe bypasses only_for in its test runner. Exercise the normal request policy.
        with patch.dict(frappe.flags, {"in_test": False}), self.assertRaises(frappe.PermissionError):
            reconcile(dry_run=False, file_names=files)
