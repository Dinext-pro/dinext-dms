import frappe
from frappe.client import save
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from dinext_common.workflow_approval.api import vote
from dinext_dms import api, approvals, constants as c, document_fields
from dinext_dms.approver_selection import assigned_users
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import snapshot_fields
from dinext_dms.tests.fixtures import set_workflow_request
from dinext_dms.tests.fixtures import AUTHOR, COMPANY, READER, RESTRICTED, REVIEWER_1, REVIEWER_2, seed
from dinext_dms.workflow_setup import (
    ASSIGNED_APPROVAL, _ensure_workflow_records, create_approval_workflow, next_selection_order,
)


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
            "custom_dinext_full_roles": [{"role": c.READER}],
        }).insert()

    def _draft(self, field_values):
        frappe.set_user(AUTHOR)
        draft = ingest(
            title="DMS-LOCAL-DEMO Assigned " + self.key, operation_id=self._request_id(), filename="assigned.txt",
            content=b"Selected workflow verification", company=COMPANY, category=self.category.name,
            field_values=field_values,
        )
        set_workflow_request(draft, c.REVIEW_REQUESTED)
        return draft.reload()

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

    def test_author_only_selection_preserves_the_existing_start_task(self):
        name = self._new_assigned_route()
        reviewer_actions = [row for row in frappe.get_doc("Workflow", name).transitions
                            if row.action in (c.APPROVE_ACTION, c.REJECT_ACTION)]
        self.assertEqual([row.allow_self_approval for row in reviewer_actions], [0, 0])
        revision = self._draft({c.APPROVAL_USERS: [{"user": AUTHOR}]})
        self.assertEqual(assigned_users(revision), [AUTHOR])
        self.assertEqual(
            approvals.approval_route(frappe.get_doc(c.DOCUMENT, revision.document), revision).name,
            name,
        )
        callbacks = tuple(frappe.db.after_commit._functions)
        with self.assertRaisesRegex(frappe.ValidationError, "No eligible approvers"):
            approvals.request_review(revision.name, self._request_id(), name)

        revision.reload()
        self.assertEqual(revision.workflow_state, c.DRAFT)
        self.assertTrue(revision.review_requested)
        self.assertFalse(revision.sealed_at or revision.review_key)
        self.assertEqual(assigned_users(revision), [AUTHOR])
        self.assertEqual(tuple(frappe.db.after_commit._functions), callbacks)
        reference = {"reference_doctype": c.REVISION, "reference_name": revision.name}
        self.assertFalse(frappe.db.exists("Workflow Task", {**reference, "workflow_state": ("!=", c.DRAFT)}))
        self.assertFalse(frappe.db.exists("Workflow Task", {**reference, "status": "Completed"}))
        self.assertFalse(frappe.db.exists("Notification Log", {
            "document_type": c.REVISION, "document_name": revision.name,
        }))
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        self.assertEqual(parent.get(c.WORKING), revision.name)
        self.assertIn(c.APPROVAL_USERS, document_fields.managed_payload(parent, revision)["editable"])
        self.assertFalse(approvals.draft_lifecycle_actions(parent, revision)["can_submit"])

    def test_reviewers_who_lose_access_leave_draft_and_can_retry_after_restoration(self):
        revision = self._draft({c.APPROVAL_USERS: [{"user": REVIEWER_1}, {"user": REVIEWER_2}]})
        key = self._request_id()
        frappe.set_user("Administrator")
        self.category.set("roles_with_access", [{"role": c.EDITOR}])
        self.category.set("custom_dinext_full_roles", [{"role": c.EDITOR}])
        self.category.save()
        frappe.set_user(AUTHOR)
        with self.assertRaisesRegex(frappe.ValidationError, "No eligible approvers"):
            approvals.request_review(revision.name, key, ASSIGNED_APPROVAL)

        self.assertEqual(revision.reload().workflow_state, c.DRAFT)
        self.assertTrue(revision.review_requested)
        self.assertFalse(revision.sealed_at or revision.review_key)
        self.assertTrue(frappe.db.exists("Workflow Process", {
            "reference_doctype": c.REVISION, "reference_name": revision.name, "status": "Prepared",
        }))
        frappe.set_user("Administrator")
        self.category.set("roles_with_access", [{"role": c.READER}])
        self.category.set("custom_dinext_full_roles", [{"role": c.READER}])
        self.category.save()
        frappe.set_user(AUTHOR)
        started = approvals.request_review(revision.name, key, ASSIGNED_APPROVAL)
        self.assertEqual(started.workflow_state, c.PENDING)
        self.assertEqual(set(self._review_tasks(started.name)), {REVIEWER_1, REVIEWER_2})

    def test_repeating_send_and_vote_keeps_one_round_and_one_recorded_vote(self):
        revision = self._draft({c.APPROVAL_USERS: [{"user": REVIEWER_1}, {"user": REVIEWER_2}]})
        request = self._request_id()
        first = approvals.request_review(revision.name, request, ASSIGNED_APPROVAL)
        self.assertEqual(first.workflow_state, c.PENDING)
        tasks = self._review_tasks(revision.name)
        self.assertEqual(set(tasks), {REVIEWER_1, REVIEWER_2})
        self.assertEqual(approvals.request_review(revision.name, request, ASSIGNED_APPROVAL).name, first.name)
        self.assertEqual(self._review_tasks(revision.name), tasks)
        with self.assertRaises(frappe.ValidationError):
            approvals.request_review(revision.name, self._request_id(), ASSIGNED_APPROVAL)
        self.assertEqual(self._review_tasks(revision.name), tasks)

        frappe.set_user(REVIEWER_1)
        vote_key = self._request_id()
        first_vote = vote(tasks[REVIEWER_1], action=c.APPROVE_ACTION, request_id=vote_key)
        saved = frappe.db.get_value("Workflow Task", tasks[REVIEWER_1], ["completed_at", "correlation_id"])
        self.assertFalse(first_vote["transitioned"])
        self.assertTrue(saved[0])
        self.assertEqual(saved[1], vote_key)
        # A completed task no longer grants the reviewer access to the working revision.
        with self.assertRaises(frappe.PermissionError):
            vote(tasks[REVIEWER_1], action=c.APPROVE_ACTION, request_id=vote_key)
        self.assertEqual(frappe.db.get_value("Workflow Task", tasks[REVIEWER_1], ["completed_at", "correlation_id"]), saved)
        self.assertEqual(self._review_tasks(revision.name), {REVIEWER_2: tasks[REVIEWER_2]})
        self.assertEqual(revision.reload().workflow_state, c.PENDING)

    def test_hidden_roster_cannot_be_set_directly_and_stale_edit_keeps_the_new_selection(self):
        revision = self._draft({c.APPROVAL_USERS: [{"user": REVIEWER_1}]})
        document = revision.document
        parent = frappe.get_doc(c.DOCUMENT, document)
        initial = document_fields.managed_payload(parent, revision)["stamp"]
        with self.assertRaises(frappe.PermissionError):
            document_fields.edit_managed(
                document, revision.name, {c.APPROVAL_ASSIGNEES: [{"user": REVIEWER_2}]},
                initial, operation_id=self._request_id(),
            )
        revision.set(c.APPROVAL_ASSIGNEES, [{"user": REVIEWER_2}])
        with self.assertRaises(frappe.PermissionError):
            save(revision.as_dict())
        self.assertEqual(assigned_users(revision.reload()), [REVIEWER_1])

        selection = [{"user": REVIEWER_2}]
        document_fields.edit_managed(
            document, revision.name, {c.APPROVAL_USERS: selection}, initial, operation_id=self._request_id(),
        )
        with self.assertRaises(frappe.TimestampMismatchError):
            document_fields.edit_managed(
                document, revision.name, {c.APPROVAL_USERS: [{"user": REVIEWER_1}]},
                initial, operation_id=self._request_id(),
            )
        self.assertEqual(assigned_users(revision.reload()), [REVIEWER_2])
        self.assertEqual(snapshot_fields(revision)[c.APPROVAL_USERS], selection)

    def _new_assigned_route(self):
        original_active = frappe.db.get_value("Workflow", ASSIGNED_APPROVAL, "is_active")
        self.addCleanup(frappe.db.set_value, "Workflow", ASSIGNED_APPROVAL, "is_active", original_active)
        frappe.db.set_value("Workflow", ASSIGNED_APPROVAL, "is_active", 0)
        return create_approval_workflow(
            "DMS Assigned QA Custom " + self.key, category=self.category.name,
            assigned_approvers=True, selection_order=next_selection_order(),
        )

    def test_custom_quorum_action_and_comment_follow_configured_workflow(self):
        name = self._new_assigned_route()
        action = "DMS Confirm " + self.key
        _ensure_workflow_records([], [action])
        reviewer_choices = {c.APPROVAL_USERS: [{"user": REVIEWER_1}, {"user": REVIEWER_2}],
                            c.EFFECTIVE_DATE: add_days(nowdate(), 2)}
        for policy, count in (("Any", 1), ("Minimum", 2)):
            with self.subTest(policy=policy):
                frappe.set_user("Administrator")
                route = frappe.get_doc("Workflow", name)
                approve = next(row for row in route.transitions if row.next_state == c.APPROVED)
                approve.update({
                    "action": action, "custom_parallel_approval_policy": policy,
                    "custom_minimum_approvals": count, "custom_comment_is_required": 1,
                })
                route.save()
                revision = self._draft(reviewer_choices)
                approvals.request_review(revision.name, self._request_id(), name)
                tasks = self._review_tasks(revision.name)
                frappe.set_user(REVIEWER_1)
                with self.assertRaises(frappe.ValidationError):
                    vote(tasks[REVIEWER_1], action=action, request_id=self._request_id(), comment="  ")
                first = vote(tasks[REVIEWER_1], action=action, request_id=self._request_id(), comment="Checked")
                self.assertEqual(first["transitioned"], count == 1)
                if count > 1:
                    frappe.set_user(REVIEWER_2)
                    last = vote(tasks[REVIEWER_2], action=action, request_id=self._request_id(), comment="Confirmed")
                    self.assertTrue(last["transitioned"])
                self.assertEqual(revision.reload().approval_outcome, c.APPROVED)
                self.assertEqual(revision.publication_status, c.AWAITING_EFFECTIVE_DATE)

    @staticmethod
    def _review_tasks(revision):
        tasks = frappe.get_all("Workflow Task", filters={
            "reference_doctype": c.REVISION, "reference_name": revision, "workflow_state": c.PENDING,
            "status": "Working", "approver": ("in", [REVIEWER_1, REVIEWER_2]),
        }, fields=["name", "approver"])
        result = {row.approver: row.name for row in tasks}
        assert len(result) == len(tasks), tasks
        return result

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
