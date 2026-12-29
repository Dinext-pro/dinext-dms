import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import cint

from dinext_dms import api, approvals, console, constants as c
from dinext_dms.approver_selection import assigned_users
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import allow_revision_write, snapshot_fields
from dinext_dms.tests.assigned_approvers_browser import make_user
from dinext_dms.tests.fixtures import set_workflow_request
from dinext_dms.tests.fixtures import COMPANY, READER, REVIEWER_1, REVIEWER_2, employee_gender, seed, seed_attachment_project
from dinext_dms.workflow_setup import ASSIGNED_APPROVAL


class TestAssignedApprovalConfiguration(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        self.run = frappe.generate_hash(length=10).lower()
        self.title = "DMS-LOCAL-DEMO Approval Settings " + self.run
        editor_roles = [c.READER, c.EDITOR, c.REGISTRAR, "Projects User"]
        if frappe.db.exists("Role", "Dinext_MDM_Group"):
            editor_roles.append("Dinext_MDM_Group")
        self.editor = make_user(self.run, "editor", editor_roles)
        self.project = seed_attachment_project(self.title, editor=self.editor)
        for user in (READER, REVIEWER_1, REVIEWER_2):
            frappe.share.add("Project", self.project, user, read=1, notify=0)
        self.category = frappe.get_doc({
            "doctype": c.CATEGORY,
            "category_name": self.title,
            c.APPROVAL_SELECTION_POLICY: "Enabled",
            "roles_with_access": [{"role": c.READER}],
            "custom_dinext_full_roles": [{"role": c.READER}],
        }).insert().name

    def test_global_and_category_policy_control_fields_in_the_card_payload(self):
        effective = self._draft("effective")
        api.submit_revision(effective.name, self._request_id())
        working = self._draft("working", {c.APPROVAL_USERS: [{"user": REVIEWER_1}]}, document=effective.document)
        frappe.set_user("Administrator")
        setting = frappe.get_meta(c.SETTINGS).get_field(c.APPROVAL_SELECTION_ENABLED)
        self.assertEqual(cint(setting.default), 0)
        original = frappe.db.get_single_value(c.SETTINGS, c.APPROVAL_SELECTION_ENABLED)
        self.addCleanup(
            frappe.db.set_single_value, c.SETTINGS, c.APPROVAL_SELECTION_ENABLED, original, update_modified=False,
        )
        for policy, global_setting, visible in (
            ("Inherit", 0, False), ("Inherit", 1, True),
            ("Enabled", 0, True), ("Enabled", 1, True),
            ("Disabled", 0, False), ("Disabled", 1, False),
        ):
            with self.subTest(policy=policy, global_setting=global_setting):
                frappe.set_user("Administrator")
                frappe.db.set_single_value(
                    c.SETTINGS, c.APPROVAL_SELECTION_ENABLED, global_setting, update_modified=False,
                )
                frappe.db.set_value(c.CATEGORY, self.category, c.APPROVAL_SELECTION_POLICY, policy)
                expected = c.APPROVAL_FIELDS if visible else set()

                frappe.set_user(self.editor)
                working_card = console.get_revision_fields(working.document, working.name)
                self.assertEqual(c.APPROVAL_FIELDS.intersection(working_card["fields"]), expected)
                self.assertEqual(c.APPROVAL_FIELDS.intersection(working_card["editable"]), expected)
                self.assertEqual(
                    working_card["values"].get(c.APPROVAL_USERS),
                    [{"user": REVIEWER_1}] if visible else None,
                )
                frappe.set_user(READER)
                effective_card = console.get_revision_fields(effective.document, effective.name)
                self.assertEqual(c.APPROVAL_FIELDS.intersection(effective_card["fields"]), expected)
                self.assertFalse(c.APPROVAL_FIELDS.intersection(effective_card["editable"]))

    def test_disabling_selection_after_save_invalidates_the_previous_review_action(self):
        draft = self._draft("stale-review", {c.APPROVAL_USERS: [{"user": REVIEWER_1}]})
        parent = frappe.get_doc(c.DOCUMENT, draft.document)
        set_workflow_request(draft, c.REVIEW_REQUESTED)
        before = approvals.draft_lifecycle_actions(parent, draft.reload())
        self.assertEqual(before["review_workflow"], ASSIGNED_APPROVAL)
        self.assertTrue(before["can_request_review"])

        frappe.set_user("Administrator")
        frappe.db.set_value(c.CATEGORY, self.category, c.APPROVAL_SELECTION_POLICY, "Disabled")
        frappe.set_user(self.editor)
        with self.assertRaises(approvals.ApprovalRouteChanged):
            api.request_review(
                draft.name, self._request_id(), expected_workflow=before["review_workflow"],
                transition_uuid=before["review_transition"]["transition_uuid"],
            )

        draft.reload()
        self.assertEqual(draft.workflow_state, c.DRAFT)
        self.assertTrue(draft.review_requested)
        self.assertFalse(draft.sealed_at)
        self.assertEqual(assigned_users(draft), [REVIEWER_1])
        self.assertFalse(frappe.db.exists(
            "Workflow Task", {"reference_doctype": c.REVISION, "reference_name": draft.name,
                              "workflow_state": ("!=", c.DRAFT)},
        ))
        current = approvals.draft_lifecycle_actions(parent, draft)
        self.assertTrue(current["can_submit"])
        self.assertFalse(current["can_request_review"])

    def test_persisted_roster_uses_exact_departments_and_active_desk_accounts(self):
        disabled = make_user(self.run, "disabled", [c.READER])
        frappe.db.set_value("User", disabled, "enabled", 0)
        website = frappe.get_doc(
            doctype="User", email=f"dms-assigned-{self.run}-web@example.test", first_name="DMS Website User",
            user_type="Website User", send_welcome_email=0,
        ).insert().name
        first, second = [make_user(self.run, label, [c.READER]) for label in ("department-a", "department-b")]
        child = make_user(self.run, "child-department", [c.READER])
        inactive_employee = make_user(self.run, "inactive-employee", [c.READER])

        parent_department = self._department("A", is_group=1)
        other_department = self._department("B")
        child_department = self._department("A1", parent_department=parent_department)
        self._employee("First", parent_department, first)
        self._employee("Second", other_department, second)
        self._employee("Child", child_department, child)
        self._employee("Without account", parent_department)
        self._employee("Inactive", parent_department, inactive_employee, status="Inactive")
        # Re-enable the linked account to distinguish the Employee filter from the User filter.
        frappe.db.set_value("User", inactive_employee, "enabled", 1)

        group_a = self._group("A", (READER, REVIEWER_1, disabled))
        group_b = self._group("B", (REVIEWER_2, first, website))
        empty_group = self._group("Empty", (disabled, website))
        draft = self._draft("directory-sources", {
            c.APPROVAL_USERS: [{"user": user} for user in (REVIEWER_1, first)],
            c.APPROVAL_GROUPS: [{"user_group": name} for name in (group_a.name, group_b.name)],
            c.APPROVAL_DEPARTMENTS: [{"department": name} for name in (parent_department, other_department)],
        })
        self.assertEqual(assigned_users(draft.reload()), sorted((READER, REVIEWER_1, REVIEWER_2, first, second)))

        empty = self._draft("empty-cohort", {c.APPROVAL_GROUPS: [{"user_group": empty_group.name}]})
        self.assertEqual(assigned_users(empty.reload()), [])
        actions = approvals.draft_lifecycle_actions(frappe.get_doc(c.DOCUMENT, empty.document), empty)
        self.assertTrue(actions["can_submit"])
        self.assertFalse(actions["can_request_review"])

    def test_editing_the_draft_refreshes_group_members_and_sealed_roster_is_immutable(self):
        group = self._group("Membership", (REVIEWER_1,))
        draft = self._draft("membership", {
            c.APPROVAL_USERS: [{"user": READER}],
            c.APPROVAL_GROUPS: [{"user_group": group.name}],
        })
        self.assertEqual(assigned_users(draft.reload()), sorted((READER, REVIEWER_1)))

        frappe.set_user("Administrator")
        group.set("user_group_members", [{"user": REVIEWER_2}])
        group.save()
        self.assertEqual(assigned_users(draft.reload()), sorted((READER, REVIEWER_1)))

        frappe.set_user(self.editor)
        payload = console.get_revision_fields(draft.document, draft.name)
        direct = [{"user": REVIEWER_1}]
        result = console.edit_document(
            draft.document, draft.name, {c.APPROVAL_USERS: direct},
            expected=payload["stamp"], operation_id=self._request_id(),
        )
        self.assertEqual(result["revision"], draft.name)
        self.assertEqual(snapshot_fields(draft.reload())[c.APPROVAL_USERS], direct)
        expected_roster = sorted((REVIEWER_1, REVIEWER_2))
        self.assertEqual(assigned_users(draft), expected_roster)
        set_workflow_request(draft, c.REVIEW_REQUESTED)
        started = api.request_review(draft.name, self._request_id(), expected_workflow=ASSIGNED_APPROVAL)
        self.assertTrue(started["sealed_at"])

        frappe.set_user("Administrator")
        group.set("user_group_members", [{"user": READER}])
        group.save()
        frappe.set_user(self.editor)
        payload = console.get_revision_fields(draft.document, draft.name)
        self.assertIn(c.APPROVAL_USERS, payload["fields"])
        self.assertNotIn(c.APPROVAL_USERS, payload["editable"])
        with self.assertRaises(frappe.PermissionError):
            console.edit_document(
                draft.document, draft.name, {c.APPROVAL_USERS: []},
                expected=payload["stamp"], operation_id=self._request_id(),
            )
        draft.reload()
        self.assertEqual(assigned_users(draft), expected_roster)
        draft.set(c.APPROVAL_ASSIGNEES, [])
        with self.assertRaises(frappe.PermissionError), allow_revision_write(mode="draft"):
            draft.save(ignore_permissions=True)
        self.assertEqual(assigned_users(draft.reload()), expected_roster)

    def _draft(self, label, fields=None, *, document=None):
        frappe.set_user(self.editor)
        destination = {"document": document} if document else {
            "company": COMPANY, "category": self.category,
            "primary_doctype": "Project", "primary_name": self.project,
        }
        return ingest(
            title=f"{self.title} {label}", filename=f"{label}.txt", content=label.encode(),
            operation_id=self._request_id(), field_values=fields, **destination,
        )

    def _group(self, label, members):
        return frappe.get_doc(
            doctype="User Group", user_group_members=[{"user": user} for user in members],
        ).insert(set_name=f"{self.title} {label}")

    def _department(self, label, **fields):
        return frappe.get_doc(
            doctype="Department", department_name=f"{self.title} {label}", company=COMPANY, **fields,
        ).insert().name

    def _employee(self, label, department, user=None, *, status="Active"):
        frappe.get_doc(
            doctype="Employee", first_name=f"{self.title} {label}", company=COMPANY, department=department,
            gender=employee_gender(), date_of_birth="1990-01-01", date_of_joining="2025-01-01", status=status,
            user_id=user, create_user_permission=0,
        ).insert()

    @staticmethod
    def _request_id():
        return frappe.generate_hash(length=20)
