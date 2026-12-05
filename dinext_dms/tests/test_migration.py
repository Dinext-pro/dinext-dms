import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from dinext_dms import constants as c


class TestLegacyMigration(TestCase):
    def setUp(self):
        from dinext_dms import migration

        self.migration = migration
        self.enterContext(patch.object(frappe, "get_system_settings", return_value=1))
        self.enterContext(patch.object(frappe, "session", new=frappe._dict(user="Administrator")))
        self.enterContext(patch.object(frappe, "local", SimpleNamespace(site="migration.test", flags=frappe._dict())))
        self.enterContext(patch.object(migration, "is_enabled", return_value=True))
        self.enterContext(patch.object(migration, "require_document"))
        self.enterContext(patch.object(migration, "document_allowed", return_value=True))
        self.target = frappe._dict(
            doctype="Project", name="PROJ-1", company="Company", creation="2026-01-30",
            meta=frappe._dict(issingle=0),
        )
        self.enterContext(patch.object(migration, "check_target", return_value=self.target))
        self.enterContext(patch.object(migration, "can_link_target", return_value=True))
        self.permission = self.enterContext(
            patch.object(migration, "legacy_file_has_permission", return_value=True)
        )
        self.enterContext(patch.object(frappe, "get_all", return_value=["reader@example.com"]))
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(frappe, "get_site_path", return_value=str(directory)))
        self.path = directory / "legacy.txt"
        self.content = b"original attachment"
        self.path.write_bytes(self.content)
        self.file = frappe._dict(
            name="FILE-1",
            file_name="legacy.txt",
            file_url="/private/files/legacy.txt",
            is_private=1,
            attached_to_doctype="Project",
            attached_to_name="PROJ-1",
            creation="2026-02-03 12:14:15",
            get_full_path=lambda: str(self.path),
        )
        self.get_doc = self.enterContext(patch.object(frappe, "get_doc", return_value=self.file))
        self.db = Mock()
        self.db.get_value.side_effect = lambda doctype, *args, **kwargs: 1 if doctype == "User" else None
        self.db.get_values.return_value = []
        self.enterContext(patch.object(frappe, "db", new=self.db))
        self.ingest = self.enterContext(patch.object(migration, "ingest"))
        self.actions = self.enterContext(patch.object(migration, "draft_lifecycle_actions", return_value={"can_submit": True}))
        self.submit = self.enterContext(patch.object(migration, "submit_revision"))

    def test_dry_run_checks_original_and_does_not_write(self):
        records = self.migration.migrate_selected(["FILE-1"], "Archive category", "Company")

        self.assertEqual(records[0]["status"], "eligible")
        self.assertEqual(records[0]["sha256"], hashlib.sha256(self.content).hexdigest())
        self.ingest.assert_not_called()
        self.submit.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_destination_cannot_add_a_reader_without_file_access(self):
        self.permission.side_effect = lambda file, permission, user: user == "Administrator"

        with self.assertRaises(frappe.PermissionError):
            self.migration.migrate_selected(["FILE-1"], "Archive category", "Company", dry_run=False)

        self.ingest.assert_not_called()

    def test_apply_records_file_identity_and_submits(self):
        draft = frappe._dict(name="REV-1", document="DOC-1", workflow_state=c.DRAFT, docstatus=0)
        self.ingest.return_value = draft
        self.get_doc.side_effect = lambda doctype, *args, **kwargs: draft if doctype == c.REVISION else self.file
        self.submit.return_value = frappe._dict(name="REV-1", document="DOC-1", workflow_state=c.SUBMITTED, docstatus=1)
        results = self.migration.migrate_selected(["FILE-1"], "Archive category", "Company", dry_run=False)

        parameters = self.ingest.call_args.kwargs
        self.assertNotIn("management_mode", parameters)
        self.assertEqual((parameters["primary_doctype"], parameters["primary_name"]), ("Project", "PROJ-1"))
        self.assertEqual(parameters["content"], self.content)
        provenance = json.loads(parameters["source_evidence"])
        self.assertEqual(provenance["file"], "FILE-1")
        self.assertEqual(provenance["creation"], self.file.creation)
        self.assertEqual(provenance["sha256"], hashlib.sha256(self.content).hexdigest())
        self.assertEqual(results[0]["status"], "registered")
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_approval_route_imports_a_working_revision(self):
        draft = frappe._dict(name="REV-1", document="DOC-1", workflow_state=c.DRAFT, docstatus=0)
        self.ingest.return_value = draft
        self.get_doc.side_effect = lambda doctype, *args, **kwargs: draft if doctype == c.REVISION else self.file
        self.actions.return_value = {"can_submit": False, "can_request_review": True}
        results = self.migration.migrate_selected(["FILE-1"], "Destination category", "Company", dry_run=False)
        self.assertEqual(results[0]["status"], "draft")
        self.assertEqual(results[0]["revision"], draft.name)
        self.submit.assert_not_called()

    def test_repeat_returns_existing_registered_copy(self):
        mapped = frappe._dict(
            name="REV-1",
            document="DOC-1",
            workflow_state=c.REGISTERED,
            docstatus=0,
            management_mode=c.ARCHIVE,
            category="Archive category",
            company="Company",
            primary_doctype="Project",
            primary_name="PROJ-1",
            primary_creation=self.target.creation,
        )
        self.db.get_value.side_effect = lambda doctype, *args, **kwargs: 1 if doctype == "User" else mapped
        results = self.migration.migrate_selected(["FILE-1"], "Archive category", "Company", dry_run=False)

        self.assertEqual(results[0]["status"], "already_registered")
        self.assertEqual(results[0]["revision"], "REV-1")
        self.ingest.assert_not_called()
        self.submit.assert_not_called()
