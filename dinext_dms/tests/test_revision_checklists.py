from uuid import uuid4

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_common.checklists import api
from dinext_common.checklists.schema import ITEMS, LISTS, SETTINGS
from dinext_dms import console, constants as c
from dinext_dms.checklists import CHANGE, SNAPSHOT
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed


class TestRevisionChecklists(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        frappe.db.savepoint("dms_checklist_test")
        self.addCleanup(self.restore)
        settings = frappe.get_single(SETTINGS)
        if c.REVISION not in {row.reference_doctype for row in settings.enabled_doctypes}:
            settings.append("enabled_doctypes", {"reference_doctype": c.REVISION})
            settings.save()
        frappe.set_user(AUTHOR)
        key = uuid4().hex
        self.revision = ingest(
            filename="checklist-qa.txt", content=b"Synthetic checklist test",
            operation_id=key, title=f"Checklist QA {key}", company=COMPANY,
            category=ARCHIVE_CATEGORY, management_mode=c.ARCHIVE,
        )

    def restore(self):
        frappe.set_user("Administrator")
        frappe.db.rollback(save_point="dms_checklist_test")
        frappe.clear_document_cache(SETTINGS, SETTINGS)

    def fields(self, revision=None):
        return console.get_revision_fields(self.revision.document, revision or self.revision.name)

    def edit(self, state, other=None):
        fields = self.fields()
        return console.edit_document(
            self.revision.document, self.revision.name, {CHANGE: state, **(other or {})},
            expected=fields["stamp"],
        )

    def sample(self, completed=1):
        first = uuid4().hex
        second = uuid4().hex
        return {
            "lists": [{"checklist_key": first, "title": "First"}, {"checklist_key": second, "title": "Second"}],
            "items": [
                {"checklist_key": first, "subject": "Collect files", "completed": completed},
                {"checklist_key": second, "subject": "Check access", "completed": 0},
            ],
        }

    def test_saves_checklists_with_other_working_revision_fields(self):
        state = self.sample()
        self.edit(state, {"title": "Synthetic checklist title"})
        fields = self.fields()
        self.assertEqual(fields["values"]["title"], "Synthetic checklist title")
        self.assertEqual(fields["checklists"]["summary"]["done"], 1)
        self.assertEqual(fields["checklists"]["summary"]["count"], 2)

    def test_carries_structure_forward_in_order_and_resets_completion(self):
        self.edit(self.sample())
        register_archive(self.revision.name, uuid4().hex)
        old_details = self.fields()["checklists"]
        copy = ingest(
            title=self.revision.title, filename="checklist-qa-next.txt", content=b"Second edition",
            operation_id=uuid4().hex, document=self.revision.document,
        )
        next_details = self.fields(copy.name)["checklists"]
        self.assertEqual([row["title"] for row in next_details["lists"]], ["First", "Second"])
        self.assertEqual([row["subject"] for row in next_details["items"]], ["Collect files", "Check access"])
        self.assertTrue({row["checklist_key"] for row in old_details["lists"]}.isdisjoint(
            row["checklist_key"] for row in next_details["lists"]
        ))
        self.assertEqual(next_details["summary"]["done"], 0)
        self.assertFalse(any(row["completed_by"] or row["completed_at"] for row in next_details["items"]))
        self.assertFalse(next_details["has_history"])
        self.assertTrue(self.fields()["checklists"]["has_history"])

    def test_edits_current_revision_without_replacing_the_approval_snapshot(self):
        self.edit(self.sample())
        register_archive(self.revision.name, uuid4().hex)
        self.revision.reload()
        metadata, checklists = self.revision.metadata_snapshot, self.revision.get(SNAPSHOT)
        self.assertTrue(checklists)
        fields = self.fields()["checklists"]
        fields["items"][0]["completed"] = 0
        self.edit({"lists": fields["lists"], "items": fields["items"]})
        self.revision.reload()
        self.assertEqual(self.revision.metadata_snapshot, metadata)
        self.assertEqual(self.revision.get(SNAPSHOT), checklists)
        self.assertEqual(self.fields()["checklists"]["summary"]["done"], 0)

    def test_read_only_user_cannot_save_released_revision(self):
        self.edit(self.sample())
        register_archive(self.revision.name, uuid4().hex)
        frappe.set_user(READER)
        fields = self.fields()
        self.assertFalse(fields["checklists"]["summary"]["can_edit"])
        with self.assertRaises(frappe.PermissionError):
            console.edit_document(self.revision.document, self.revision.name, {CHANGE: self.sample()},
                                  expected=fields["stamp"])

    def test_stale_combined_save_leaves_parent_and_checklists_unchanged(self):
        state = self.sample(0)
        before = self.fields()
        self.edit(state)
        with self.assertRaises(frappe.TimestampMismatchError):
            console.edit_document(self.revision.document, self.revision.name,
                                  {CHANGE: {"lists": [], "items": []}, "description": "Stale"},
                                  expected=before["stamp"])
        self.revision.reload()
        self.assertEqual(len(self.revision.get(LISTS)), 2)
        self.assertEqual(len(self.revision.get(ITEMS)), 2)
        self.assertFalse(api.history(c.REVISION, self.revision.name)["events"])
