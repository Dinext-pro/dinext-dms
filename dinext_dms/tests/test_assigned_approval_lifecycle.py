from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate

from dinext_common.workflow_approval.api import vote
from dinext_dms import api, constants as c, document_fields, release
from dinext_dms.approver_selection import assigned_users
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import snapshot_fields
from dinext_dms.tests.assigned_approvers_browser import make_case
from dinext_dms.tests.fixtures import start_review
from dinext_dms.tests.fixtures import AUTHOR, READER, REVIEWER_1, REVIEWER_2, seed, seed_attachment_project
from dinext_dms.workflow_setup import ASSIGNED_APPROVAL


class TestAssignedApprovalLifecycle(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        self.run_id = frappe.generate_hash(length=12)
        title = "DMS-LOCAL-DEMO Assigned Lifecycle " + self.run_id
        self.project = seed_attachment_project(title)
        for user in (READER, REVIEWER_1, REVIEWER_2):
            frappe.share.add("Project", self.project, user, read=1, notify=0)
        self.category = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": title,
            c.APPROVAL_SELECTION_POLICY: "Enabled", "roles_with_access": [{"role": c.READER}],
            "custom_dinext_full_roles": [{"role": c.READER}],
        }).insert().name

    def _start(self, revision, reviewers):
        frappe.set_user(AUTHOR)
        start_review(revision.name, frappe.generate_hash(), ASSIGNED_APPROVAL)
        tasks = frappe.get_all("Workflow Task", filters={
            "reference_doctype": c.REVISION, "reference_name": revision.name, "workflow": ASSIGNED_APPROVAL,
            "workflow_state": c.PENDING, "status": "Working",
        }, fields=["approver", "name"])
        self.assertCountEqual([row.approver for row in tasks], [AUTHOR, *reviewers])
        return {row.approver: row.name for row in tasks}

    def _case(self, label, date=None):
        reviewers = (REVIEWER_1, REVIEWER_2)
        fields = {c.APPROVAL_USERS: [{"user": user} for user in reviewers]}
        if date:
            fields[c.EFFECTIVE_DATE] = str(date)
        frappe.set_user(AUTHOR)
        case = make_case(self.run_id, label, self.category, self.project, fields)
        previous = frappe.get_doc(c.REVISION, case["effective"])
        revision = frappe.get_doc(c.REVISION, case["revision"])
        return previous, revision, self._start(revision, reviewers)

    def _vote(self, tasks, user, action=c.APPROVE_ACTION, comment=None):
        frappe.set_user(user)
        return vote(tasks[user], action=action, comment=comment, request_id=frappe.generate_hash())

    def _pointers(self, document, effective, working=None):
        actual, pending = frappe.db.get_value(c.DOCUMENT, document, [c.EFFECTIVE, c.WORKING])
        self.assertEqual((actual, pending or None), (effective, working))

    def test_all_selected_votes_publish_immediately_or_on_the_effective_date(self):
        today = getdate()
        for label, date in (("immediate", None), ("scheduled", add_days(today, 2))):
            with self.subTest(case=label):
                previous, revision, tasks = self._case(label, date)
                self._vote(tasks, REVIEWER_1)
                self.assertFalse(revision.reload().approval_outcome)
                self._pointers(revision.document, previous.name, revision.name)
                self._vote(tasks, REVIEWER_2)
                self.assertEqual(revision.reload().approval_outcome, c.APPROVED)
                if date:
                    self.assertEqual(getdate(revision.effective_date), date)
                    self.assertEqual((revision.publication_status, revision.docstatus), (c.AWAITING_EFFECTIVE_DATE, 0))
                    self.assertFalse(release.activate_revision(revision.name))
                    self._pointers(revision.document, previous.name, revision.name)
                    self.assertEqual(previous.reload().docstatus, 1)
                    with patch.object(release, "getdate", side_effect=lambda value=None: getdate(value) if value else date):
                        self.assertTrue(release.activate_revision(revision.name))
                        self.assertFalse(release.activate_revision(revision.name))
                self._pointers(revision.document, revision.name)
                self.assertEqual((revision.reload().publication_status, revision.docstatus), (c.EFFECTIVE_STATUS, 1))
                self.assertEqual((previous.reload().docstatus, previous.superseded_by), (2, revision.name))

    def test_author_can_withdraw_with_an_explanation(self):
        previous, revision, tasks = self._case("withdrawal")
        note = "Withdraw this draft while we update the contract."
        self._vote(tasks, AUTHOR, c.WITHDRAW_ACTION, note)
        self.assertEqual((revision.reload().approval_outcome, revision.docstatus), (c.WITHDRAWN, 0))
        self.assertEqual(revision.publication_status, c.WITHDRAWN)
        self._pointers(revision.document, previous.name)
        self.assertEqual(previous.reload().docstatus, 1)
        self.assertEqual(frappe.db.get_value("Workflow Task", tasks[AUTHOR], ["status", "action", "vote_comment"]),
                         ("Completed", c.WITHDRAW_ACTION, note))
        self.assertFalse(frappe.db.exists("Workflow Task", {"reference_name": revision.name, "status": "Working"}))

    def test_rejection_preserves_votes_and_starts_rework_with_a_new_cohort(self):
        previous, rejected, tasks = self._case("rework")
        approved_note = "The pricing has been verified."
        rejected_note = "Correct the delivery date in clause 3."
        self._vote(tasks, REVIEWER_1, comment=approved_note)
        for missing in (None, "   "):
            with self.subTest(comment=missing), self.assertRaises(frappe.ValidationError):
                self._vote(tasks, REVIEWER_2, c.REJECT_ACTION, missing)
            self.assertEqual(frappe.db.get_value("Workflow Task", tasks[REVIEWER_2], "status"), "Working")
            self.assertFalse(rejected.reload().approval_outcome)
        self._vote(tasks, REVIEWER_2, c.REJECT_ACTION, rejected_note)
        self.assertEqual((rejected.reload().workflow_state, rejected.approval_outcome, rejected.docstatus),
                         (c.REJECTED, c.REJECTED, 0))
        self._pointers(rejected.document, previous.name)
        self.assertFalse(frappe.db.exists("Workflow Task", {"reference_name": rejected.name, "status": "Working"}))

        old_choices = snapshot_fields(rejected)[c.APPROVAL_USERS]
        frappe.set_user(AUTHOR)
        successor = ingest(
            document=rejected.document, title=rejected.title, filename="corrected.txt",
            content=b"Corrected delivery date in clause 3", operation_id=frappe.generate_hash(),
        )
        self.assertEqual(successor.predecessor, rejected.name)
        self.assertEqual(snapshot_fields(successor)[c.APPROVAL_USERS], old_choices)
        self.assertCountEqual(assigned_users(successor), [REVIEWER_1, REVIEWER_2])
        parent = frappe.get_doc(c.DOCUMENT, rejected.document)
        form = document_fields.managed_payload(parent, successor)
        replacement = [REVIEWER_2, READER]
        document_fields.edit_managed(
            parent.name, successor.name, {c.APPROVAL_USERS: [{"user": user} for user in replacement]},
            form["stamp"], operation_id=frappe.generate_hash(),
        )
        self.assertCountEqual(assigned_users(successor.reload()), replacement)
        new_tasks = self._start(successor, replacement)
        self.assertTrue(set(tasks.values()).isdisjoint(new_tasks.values()))
        self._vote(new_tasks, REVIEWER_2)
        self.assertFalse(successor.reload().approval_outcome)
        self._vote(new_tasks, READER)
        self._pointers(rejected.document, successor.name)
        self.assertEqual((successor.reload().approval_outcome, successor.docstatus), (c.APPROVED, 1))
        self.assertEqual(snapshot_fields(rejected.reload())[c.APPROVAL_USERS], old_choices)
        self.assertCountEqual(assigned_users(rejected), [REVIEWER_1, REVIEWER_2])
        for user, action, note in ((REVIEWER_1, c.APPROVE_ACTION, approved_note),
                                   (REVIEWER_2, c.REJECT_ACTION, rejected_note)):
            self.assertEqual(
                frappe.db.get_value("Workflow Task", tasks[user], ["reference_name", "status", "action", "vote_comment"]),
                (rejected.name, "Completed", action, note),
            )
