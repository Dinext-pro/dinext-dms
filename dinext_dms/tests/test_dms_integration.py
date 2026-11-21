from unittest.mock import patch

import frappe
from dinext_common.workflow_approval.api import vote
from dinext_common.workflow_approval.permissions import _has_source_read_permission
from document_management import managed_link
from doctype_permission.doctype_permission.batch_read import readable_document_names
from frappe.tests.utils import FrappeTestCase

from dinext_dms import api, approvals, catalog, console
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import (
    ARCHIVE_CATEGORY,
    AUTHOR,
    COMPANY,
    CONTROLLED_CATEGORY,
    READER,
    RESTRICTED,
    REVIEWER_1,
    REVIEWER_2,
    seed,
)


class TestDocumentUseCases(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed()

    def tearDown(self):
        frappe.set_user("Administrator")

    def make_revision(
        self,
        *,
        document=None,
        content=b"Dinext archive acceptance",
        number="A-100",
        controlled=False,
        operation=None,
    ):
        frappe.set_user(AUTHOR)
        return ingest(
            title="Acceptance agreement" if controlled else "Acceptance scan",
            document_number=number,
            operation_id=operation or self.request_id(),
            filename="acceptance.txt",
            content=content,
            document=document,
            company=COMPANY if not document else None,
            category=(CONTROLLED_CATEGORY if controlled else ARCHIVE_CATEGORY) if not document else None,
            management_mode=(c.CONTROLLED if controlled else c.ARCHIVE) if not document else None,
        )

    def request_id(self):
        return frappe.generate_hash(length=25)

    def test_archive_registration_access_and_replay(self):
        operation = self.request_id()
        draft = self.make_revision(operation=operation)
        self.assertEqual(self.make_revision(operation=operation).name, draft.name)
        with self.assertRaises(frappe.ValidationError):
            self.make_revision(operation=operation, number="different")
        registered = register_archive(draft.name, self.request_id())
        self.assertEqual(registered.workflow_state, c.REGISTERED)
        self.assertEqual(catalog.detail(draft.document)["effective"]["name"], draft.name)
        self.assertFalse(
            frappe.db.exists("Workflow Task", {"reference_doctype": c.REVISION, "reference_name": draft.name})
        )

        frappe.set_user(READER)
        self.assertEqual(api.read_revision(draft.name).get_data(), b"Dinext archive acceptance")
        original = frappe.get_doc("File", draft.original_file)
        self.assertFalse(frappe.has_permission("File", "read", doc=original))
        with self.assertRaises(frappe.PermissionError):
            frappe.set_user(RESTRICTED)
            api.read_revision(draft.name)

    def test_parallel_approval_publishes_once_and_pins_original(self):
        original = self.make_revision(controlled=True)
        requested = approvals.request_review(original.name, self.request_id())
        self.assertEqual(requested.workflow_state, c.PENDING)
        self._vote(original.name, REVIEWER_1)
        self.assertFalse(frappe.db.get_value(c.DOCUMENT, original.document, c.EFFECTIVE))
        self._vote(original.name, REVIEWER_2)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, original.document, c.EFFECTIVE), original.name)

        next_revision = self.make_revision(document=original.document, controlled=True, number="A-101")
        self.assertEqual(next_revision.original_file, original.original_file)
        self.assertEqual(next_revision.source_version_id, original.source_version_id)
        self.assertNotEqual(next_revision.content_fingerprint, original.content_fingerprint)
        approvals.request_review(next_revision.name, self.request_id())
        frappe.set_user(READER)
        self.assertEqual(catalog.detail(original.document)["effective"]["name"], original.name)
        self.assertIsNone(catalog.detail(original.document)["working"])
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(next_revision.name)
        self._vote(next_revision.name, REVIEWER_1, c.REJECT_ACTION)
        self.assertEqual(frappe.db.get_value(c.REVISION, next_revision.name, "workflow_state"), c.REJECTED)
        self.assertEqual(frappe.db.get_value(c.REVISION, next_revision.name, "review_requested"), 0)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, original.document, c.EFFECTIVE), original.name)
        successor = self.make_revision(document=original.document, controlled=True, number="A-102")
        self.assertEqual(successor.predecessor, next_revision.name)

    def test_my_approvals_view_uses_live_assignments_and_filters(self):
        original = self.make_revision(controlled=True, number=self.request_id())
        approvals.request_review(original.name, self.request_id())
        self._vote(original.name, REVIEWER_1)
        self._vote(original.name, REVIEWER_2)

        number = self.request_id()
        pending = self.make_revision(document=original.document, controlled=True, number=number)
        approvals.request_review(pending.name, self.request_id())
        filters = {"my_approvals": True, "categories": [CONTROLLED_CATEGORY], "company": COMPANY, "query": number}

        effective_filters = {"query": original.document_number}
        frappe.set_user(REVIEWER_1)

        # The normal catalog keeps the effective revision and marks the pending one separately.
        with patch(
            "dinext_dms.catalog._personal_approval_revisions", wraps=catalog._personal_approval_revisions
        ) as queue:
            row, = console.list_documents(effective_filters)["items"]
            queue.assert_called_once_with({pending.name})
        self.assertEqual(row["name"], original.name)
        self.assertEqual(row["action_revision"], pending.name)

        def read_only_effective(revision, user, parent=None):
            return revision.name != pending.name

        with patch("dinext_dms.catalog.revision_allowed", side_effect=read_only_effective):
            row, = console.list_documents(effective_filters)["items"]
            self.assertNotIn("action_revision", row)

        detail = console.get_document(pending.document)
        self.assertNotIn("approval_actions", detail["effective"])
        actions = {action["label"]: action for action in detail["working"]["approval_actions"]}
        self.assertEqual(set(actions), {"Approve", "Reject"})
        self.assertTrue(actions["Reject"]["comment_is_required"])
        self.assertNotEqual(actions["Approve"]["transition_uuid"], actions["Reject"]["transition_uuid"])
        view = console.save_saved_view("My active approvals", filters)
        saved_filters = next(row["filters"] for row in console.list_saved_views() if row["name"] == view["name"])
        self.assertTrue(saved_filters["my_approvals"])
        self.assertEqual([item["name"] for item in console.list_documents(saved_filters)["items"]], [pending.name])
        self.assertEqual(console.list_documents({**saved_filters, "scope": "archive"})["items"], [])
        self.assertEqual(console.list_documents({**saved_filters, "query": "non-matching query"})["items"], [])

        frappe.set_user(READER)
        self.assertEqual(console.list_documents(filters)["items"], [])
        self.assertIsNone(console.get_document(pending.document)["working"])
        row, = console.list_documents(effective_filters)["items"]
        self.assertNotIn("action_revision", row)

        self._vote(pending.name, REVIEWER_1)
        self.assertEqual(console.list_documents(saved_filters)["items"], [])
        row, = console.list_documents(effective_filters)["items"]
        self.assertNotIn("action_revision", row)
        working = console.get_document(pending.document)["working"]
        self.assertFalse(working and working["approval_actions"])
        frappe.set_user(REVIEWER_2)
        self.assertEqual([item["name"] for item in console.list_documents(filters)["items"]], [pending.name])
        row, = console.list_documents(effective_filters)["items"]
        self.assertEqual(row["name"], original.name)
        self.assertEqual(row["action_revision"], pending.name)

    def test_active_delegate_can_vote_with_both_identities(self):
        from frappe.utils import add_days, today

        if "dinext_deputies" not in frappe.get_installed_apps():
            self.skipTest("Requires Dinext Deputies")
        pending = self.make_revision(controlled=True, number=self.request_id())
        approvals.request_review(pending.name, self.request_id())
        frappe.set_user("Administrator")
        assignment = frappe.get_doc({
            "doctype": "User Delegate",
            "delegator": REVIEWER_1,
            "delegate": AUTHOR,
            "from_date": add_days(today(), -2),
            "to_date": add_days(today(), -1),
        }).insert(ignore_permissions=True)

        frappe.set_user(REVIEWER_1)
        frappe.session.data.impersonated_by = AUTHOR
        filters = {"my_approvals": True, "query": pending.document_number}
        task = frappe.db.get_value(
            "Workflow Task", {"reference_name": pending.name, "approver": REVIEWER_1, "status": "Working"}, "name"
        )
        self.assertTrue(task)
        self.assertNotIn("action_revision", console.list_documents(filters)["items"][0])
        self.assertEqual(console.get_document(pending.document)["working"]["approval_actions"], [])
        with self.assertRaises(frappe.PermissionError):
            vote(task, action=c.APPROVE_ACTION, request_id=self.request_id())

        frappe.db.set_value("User Delegate", assignment.name, "to_date", today())
        row, = console.list_documents(filters)["items"]
        self.assertEqual(row["action_revision"], pending.name)
        actions = console.get_document(pending.document)["working"]["approval_actions"]
        self.assertIn(task, [action["task_name"] for action in actions])

        frappe.db.delete("User Delegate", {"name": assignment.name})
        with self.assertRaises(frappe.PermissionError):
            vote(task, action=c.APPROVE_ACTION, request_id=self.request_id())

        frappe.get_doc({
            "doctype": "User Delegate",
            "delegator": REVIEWER_1,
            "delegate": AUTHOR,
            "from_date": today(),
            "to_date": today(),
        }).insert(ignore_permissions=True)
        result = vote(task, action=c.APPROVE_ACTION, request_id=self.request_id())
        self.assertEqual(result["status"], "Completed")
        self.assertEqual(frappe.db.get_value("Workflow Task", task, ["performed_by", "performed_as"]), (AUTHOR, REVIEWER_1))
        self.assertEqual(console.list_documents(filters)["items"], [])

    def test_standard_permissions_protect_revision_and_raw_document(self):
        created = self.make_revision(number=self.request_id())
        revision = frappe.get_doc(c.REVISION, created.name)
        source = {"reference_doctype": c.REVISION, "reference_name": revision.name}
        query = {"name": revision.name}

        frappe.set_user(READER)
        self.assertFalse(revision.has_permission("read"))
        self.assertFalse(frappe.has_permission(c.REVISION, doc=revision))
        self.assertFalse(_has_source_read_permission(source, READER))
        self.assertEqual(readable_document_names(c.REVISION, [revision.name]), set())
        self.assertEqual(frappe.get_list(c.REVISION, filters=query, pluck="name"), [])
        self.assertEqual(managed_link.search_link(c.REVISION, revision.name, ignore_user_permissions=True), [])
        for doctype, name in ((c.REVISION, revision.name), (c.DOCUMENT, revision.document)):
            with self.assertRaises(frappe.PermissionError):
                managed_link.validate_link(doctype, name, ["name"])
            with self.assertRaises(frappe.PermissionError):
                managed_link.get_link_title(doctype, name)

        frappe.set_user("Administrator")
        self.assertTrue(frappe.has_permission(c.REVISION, doc=revision))
        for doctype, name in ((c.REVISION, revision.name), (c.DOCUMENT, revision.document)):
            share = {"doctype": "DocShare", "share_doctype": doctype, "share_name": name, "read": 1}
            for target in ({"user": READER}, {"everyone": 1}):
                with self.assertRaises(frappe.PermissionError):
                    frappe.get_doc({**share, **target}).insert(ignore_permissions=True)

        # Model a legacy row that predates the application validation.
        legacy = frappe.get_doc({**share, "name": self.request_id(), "user": READER})
        legacy.share_doctype = c.REVISION
        legacy.share_name = revision.name
        legacy.db_insert()
        try:
            frappe.set_user(READER)
            with self.assertRaises(frappe.PermissionError):
                frappe.get_list(c.REVISION, filters=query, pluck="name")
            with self.assertRaises(frappe.PermissionError):
                frappe.has_permission(c.REVISION, doc=revision)
        finally:
            frappe.db.delete("DocShare", {"name": legacy.name})

        frappe.set_user(AUTHOR)
        register_archive(revision.name, self.request_id())
        frappe.set_user(READER)
        self.assertEqual(frappe.get_list(c.REVISION, filters=query, pluck="name"), [revision.name])
        self.assertTrue(_has_source_read_permission(source, READER))
        self.assertEqual(readable_document_names(c.REVISION, [revision.name]), {revision.name})
        self.assertEqual(managed_link.validate_link(c.REVISION, revision.name).name, revision.name)

    def test_identical_bytes_in_separate_documents_have_independent_files(self):
        first = self.make_revision()
        second = self.make_revision()
        self.assertEqual(first.original_sha256, second.original_sha256)
        self.assertNotEqual(first.original_file, second.original_file)
        paths = [frappe.db.get_value("File", row.original_file, "file_url") for row in (first, second)]
        self.assertNotEqual(*paths)

    def test_publication_failure_keeps_the_previous_effective_revision(self):
        first = self.make_revision(controlled=True)
        approvals.request_review(first.name, self.request_id())
        self._vote(first.name, REVIEWER_1)
        self._vote(first.name, REVIEWER_2)
        second = self.make_revision(document=first.document, controlled=True, content=b"New material")
        approvals.request_review(second.name, self.request_id())
        self._vote(second.name, REVIEWER_1)

        with patch(
            "dinext_dms.revisions.verify_snapshot", side_effect=frappe.ValidationError("Acceptance failure")
        ):
            result = self._vote(second.name, REVIEWER_2)

        self.assertFalse(result["transitioned"])
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, first.document, c.EFFECTIVE), first.name)
        self.assertEqual(frappe.db.get_value(c.REVISION, second.name, "workflow_state"), c.PENDING)
        self.assertEqual(result["round_status"], "Conflicted")

    def test_no_route_leaves_controlled_draft_working(self):
        name = "DMS No Route " + self.request_id()
        frappe.get_doc(
            {
                "doctype": c.CATEGORY,
                "category_name": name,
                c.CATEGORY_MODE: c.CONTROLLED,
                "roles_with_access": [{"role": c.READER}],
            }
        ).insert()
        frappe.set_user(AUTHOR)
        revision = ingest(
            title="Without a route",
            operation_id=self.request_id(),
            filename="pending.txt",
            content=b"pending",
            company=COMPANY,
            category=name,
            management_mode=c.CONTROLLED,
        )
        with self.assertRaises(frappe.ValidationError):
            approvals.request_review(revision.name, self.request_id())
        revision.reload()
        self.assertEqual(revision.workflow_state, c.DRAFT)
        self.assertFalse(revision.sealed_at)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, revision.document, c.WORKING), revision.name)

    def _vote(self, revision, user, action=c.APPROVE_ACTION):
        frappe.set_user(user)
        name = frappe.db.get_value(
            "Workflow Task",
            {
                "reference_doctype": c.REVISION,
                "reference_name": revision,
                "approver": user,
                "status": "Working",
            },
            "name",
        )
        self.assertTrue(name, "Approval must appear in the existing queue")
        return vote(name, action=action, request_id=self.request_id(), comment="Decision for acceptance")
