import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from dinext_common.workflow_approval.api import vote
from dinext_dms import api, approvals, constants as c, document_fields
from dinext_dms.approver_selection import assigned_users
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import snapshot_fields
from dinext_dms.tests.fixtures import AUTHOR, COMPANY, READER, RESTRICTED, REVIEWER_1, REVIEWER_2, seed
from dinext_dms.workflow_setup import ASSIGNED_APPROVAL, create_approval_workflow, next_selection_order


class TestAssignedApprovalWorkflow(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        self.key = frappe.generate_hash(length=10)
        self.category = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": "DMS-LOCAL-DEMO Assigned QA " + self.key,
            c.APPROVAL_SELECTION_POLICY: "Enabled",
            "roles_with_access": [{"role": c.READER}],
        }).insert()

    def _draft(self, field_values):
        frappe.set_user(AUTHOR)
        return ingest(
            title="DMS-LOCAL-DEMO Assigned " + self.key, operation_id=self._request_id(), filename="assigned.txt",
            content=b"Selected workflow verification", company=COMPANY, category=self.category.name,
            field_values=field_values,
        )

    def test_stored_users_select_the_higher_priority_route_and_use_existing_permissions(self):
        # Some installations customize native User Group permissions.
        if frappe.db.exists("Role", "Dinext_MDM_Group"):
            frappe.get_doc("User", AUTHOR).add_roles("Dinext_MDM_Group")
        frappe.get_doc("User", REVIEWER_2).remove_roles(c.APPROVER)
        ordinary = create_approval_workflow(
            "DMS Assigned QA Ordinary " + self.key, category=self.category.name,
            selection_order=next_selection_order(),
        )
        group = frappe.get_doc({
            "doctype": "User Group", "user_group_members": [
                {"user": user} for user in (REVIEWER_1, REVIEWER_2, RESTRICTED)
            ],
        }).insert(set_name="DMS Assigned QA " + self.key)
        revision = self._draft({
            c.APPROVAL_USERS: [{"user": REVIEWER_1}],
            c.APPROVAL_GROUPS: [{"user_group": group.name}],
            c.EFFECTIVE_DATE: add_days(nowdate(), 2),
        })
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        self.assertFalse(parent.get(c.APPROVAL_USERS))
        self.assertEqual(snapshot_fields(revision)[c.APPROVAL_USERS], [{"user": REVIEWER_1}])
        self.assertEqual(assigned_users(revision.reload()), sorted((REVIEWER_1, REVIEWER_2, RESTRICTED)))
        self.assertEqual(approvals.draft_lifecycle_actions(parent, revision)["review_workflow"], ASSIGNED_APPROVAL)
        group_rows = frappe.get_list(
            "User Group Member", parent_doctype="User Group", fields=["parent"],
            filters={"parent": ("in", [group.name, revision.name])},
        )
        self.assertEqual([row.parent for row in group_rows], [group.name] * 3)

        frappe.set_user("Administrator")
        group.append("user_group_members", {"user": READER})
        group.save()
        frappe.db.set_value(c.CATEGORY, self.category.name, c.APPROVAL_SELECTION_POLICY, "Disabled")
        self.assertEqual(approvals.approval_route(parent, revision).name, ordinary)
        frappe.db.set_value(c.CATEGORY, self.category.name, c.APPROVAL_SELECTION_POLICY, "Enabled")

        frappe.set_user(AUTHOR)
        with self.assertRaises(approvals.ApprovalRouteChanged):
            api.submit_revision(revision.name, self._request_id())
        started = approvals.request_review(revision.name, self._request_id(), ASSIGNED_APPROVAL)
        self.assertEqual(assigned_users(started), sorted((REVIEWER_1, REVIEWER_2, RESTRICTED)))

        frappe.set_user("Administrator")
        frappe.db.set_value(c.CATEGORY, self.category.name, c.APPROVAL_SELECTION_POLICY, "Disabled")
        tasks = frappe.get_all("Workflow Task", filters={
            "reference_doctype": c.REVISION, "reference_name": revision.name, "status": "Working",
        }, fields=["name", "approver"])
        reviewer_tasks = [row for row in tasks if row.approver != AUTHOR]
        self.assertEqual(sorted(row.approver for row in reviewer_tasks), sorted((REVIEWER_1, REVIEWER_2)))
        assigned = {row.approver: row.name for row in reviewer_tasks}

        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            vote(assigned[REVIEWER_1], action=c.APPROVE_ACTION, request_id=self._request_id())

        frappe.set_user("Administrator")
        frappe.get_doc("User", REVIEWER_2).remove_roles(c.READER)
        frappe.set_user(REVIEWER_2)
        with self.assertRaises(frappe.PermissionError):
            vote(assigned[REVIEWER_2], action=c.APPROVE_ACTION, request_id=self._request_id())
        frappe.set_user("Administrator")
        frappe.get_doc("User", REVIEWER_2).add_roles(c.READER)
        for user in (REVIEWER_1, REVIEWER_2):
            frappe.set_user(user)
            vote(assigned[user], action=c.APPROVE_ACTION, request_id=self._request_id())
            if user == REVIEWER_1:
                self.assertFalse(revision.reload().get("approval_outcome"))
        self.assertEqual(revision.reload().get("approval_outcome"), c.APPROVED)
        self.assertEqual(revision.publication_status, c.AWAITING_EFFECTIVE_DATE)
        self.assertEqual(revision.docstatus, 0)

    def test_a_saved_roster_does_not_block_submit_when_no_workflow_matches(self):
        revision = self._draft({c.APPROVAL_USERS: [{"user": REVIEWER_1}]})
        self.assertEqual(assigned_users(revision), [REVIEWER_1])
        frappe.set_user("Administrator")
        original_active = frappe.db.get_value("Workflow", ASSIGNED_APPROVAL, "is_active")
        self.addCleanup(frappe.db.set_value, "Workflow", ASSIGNED_APPROVAL, "is_active", original_active)
        frappe.db.set_value("Workflow", ASSIGNED_APPROVAL, "is_active", 0)
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        frappe.set_user(READER)
        self.assertFalse(approvals.draft_lifecycle_actions(parent, revision)["can_submit"])
        frappe.set_user(AUTHOR)
        self.assertTrue(approvals.draft_lifecycle_actions(parent, revision)["can_submit"])
        api.submit_revision(revision.name, self._request_id())
        self.assertEqual(revision.reload().docstatus, 1)
        self.assertEqual(assigned_users(revision), [REVIEWER_1])

        native_draft = self._draft({c.APPROVAL_USERS: [{"user": REVIEWER_1}]})
        native_draft.set(c.APPROVAL_ASSIGNEES, [])
        native_draft.submit()
        self.assertEqual(native_draft.reload().docstatus, 1)
        self.assertEqual(assigned_users(native_draft), [REVIEWER_1])

    def test_disabled_tab_retains_historical_choices_and_does_not_require_hidden_fields(self):
        if frappe.db.exists("Role", "Dinext_MDM_Group"):
            frappe.get_doc("User", AUTHOR).add_roles("Dinext_MDM_Group")
        group = frappe.get_doc({
            "doctype": "User Group", "user_group_members": [{"user": REVIEWER_1}],
        }).insert(set_name="DMS Inactive Approval Group " + self.key)
        revision = self._draft({c.APPROVAL_GROUPS: [{"user_group": group.name}]})

        frappe.set_user("Administrator")
        self.category.set(c.APPROVAL_SELECTION_POLICY, "Disabled")
        self.category.append(document_fields.FIELD_RULES, {"fieldname": c.APPROVAL_GROUPS, "required": 1})
        self.category.save()
        frappe.delete_doc("User Group", group.name)

        frappe.set_user(AUTHOR)
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        payload = document_fields.managed_payload(parent, revision)
        self.assertNotIn(c.APPROVAL_GROUPS, payload["fields"])
        document_fields.edit_managed(
            parent.name, revision.name, {"description": "<p>Updated draft</p>"},
            payload["stamp"], operation_id=self._request_id(),
        )
        self.assertEqual(snapshot_fields(revision.reload())[c.APPROVAL_GROUPS], [{"user_group": group.name}])
        self.assertEqual(assigned_users(revision), [])
        self.assertFalse(assigned_users(self._draft({})))

    @staticmethod
    def _request_id():
        return frappe.generate_hash(length=20)
