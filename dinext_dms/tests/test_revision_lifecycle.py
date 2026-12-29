from contextlib import ExitStack
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from dinext_dms import approvals, constants as c, revisions
from dinext_dms.identity import canonical_json, fingerprint


class TestRevisionLifecycle(TestCase):
    def test_published_states_include_legacy_decisions(self):
        accepted = {(c.SUBMITTED, 1), (c.APPROVED, 1), (c.APPROVED, 0), (c.REGISTERED, 0)}
        for state in (c.DRAFT, c.PENDING, *c.TERMINAL):
            for status in (0, 1, 2):
                with self.subTest(state=state, status=status):
                    record = frappe._dict(workflow_state=state, docstatus=status)
                    self.assertEqual(revisions.is_published_revision(record), (state, status) in accepted)

    def test_both_snapshot_schemas_verify_without_rewriting(self):
        parent = frappe._dict(name="document", category="category")
        parent[c.MANAGEMENT_MODE] = c.ARCHIVE
        record = frappe._dict(title="Original", document_number="1", original_sha256="hash")
        metadata = revisions.snapshot(parent, title="Original", number="1", original_sha256="hash")
        self.assertEqual(metadata["schema"], 2)
        self.assertNotIn("management_mode", metadata)
        historical = dict(metadata, schema=1, management_mode=c.ARCHIVE)
        with patch.object(revisions, "read_original") as original:
            for data in (metadata, historical):
                record.metadata_snapshot = canonical_json(data)
                record.content_fingerprint = fingerprint(data)
                revisions.verify_snapshot(parent, record)
                self.assertEqual(record.metadata_snapshot, canonical_json(data))
                self.assertEqual(record.content_fingerprint, fingerprint(data))
            self.assertEqual(original.call_count, 2)

    def test_route_error_keeps_both_actions_disabled(self):
        parent = frappe._dict(name="document", **{c.WORKING: "revision"})
        record = frappe._dict(name="revision", document=parent.name, docstatus=0, workflow_state=c.DRAFT)
        with (
            patch.object(approvals, "document_allowed", return_value=True),
            patch.object(frappe, "session", frappe._dict(user="author@example.test")),
            patch.object(approvals, "approval_route", side_effect=frappe.ValidationError("Broken condition")) as route,
            patch.object(frappe, "clear_last_message"),
        ):
            actions = approvals.draft_lifecycle_actions(parent, record)
        route.assert_called_once_with(parent, record, validate=True)
        self.assertFalse(actions["can_submit"])
        self.assertFalse(actions["can_request_review"])
        self.assertEqual(actions["routing_error"], "Broken condition")

    def test_submit_checks_native_permissions_and_route_before_publication(self):
        parent = frappe._dict(name="document")
        parent[c.WORKING] = "revision"
        record = frappe._dict(name="revision", document="document", docstatus=0, workflow_state=c.DRAFT)
        record.check_permission = Mock()

        def fail(message, exc=frappe.ValidationError):
            raise exc(message)

        with ExitStack() as stack:
            stack.enter_context(patch.object(revisions, "lock_revision", return_value=(parent, record)))
            stack.enter_context(patch.object(revisions, "require_revision"))
            stack.enter_context(patch("dinext_dms.ingestion.validated_operation", return_value="operation"))
            stack.enter_context(patch.object(approvals, "approval_route", return_value=Mock()))
            stack.enter_context(patch.object(frappe, "throw", side_effect=fail))
            stack.enter_context(patch.object(revisions, "_", side_effect=lambda text: text))
            with self.assertRaises(approvals.ApprovalRouteChanged):
                revisions.submit_revision("revision", "request-id")
        self.assertEqual([call.args for call in record.check_permission.call_args_list], [("write",), ("submit",)])
        self.assertFalse(record.sealed_at)
        self.assertFalse(record.register_key)
        self.assertEqual(record.workflow_state, c.DRAFT)


    def test_workflow_withdrawal_uses_editor_permission_for_the_assigned_actor(self):
        parent = frappe._dict(name="document", **{c.WORKING: "revision"})
        record = frappe._dict(
            name="revision", document=parent.name, owner="author@example.test",
            docstatus=0, workflow_state=c.PENDING, review_requested=1, sealed_at="2026-12-01",
        )
        actor = "editor@example.test"

        def fail(message, exc=frappe.ValidationError):
            raise exc(message)

        with (
            patch.object(frappe, "get_doc", return_value=parent),
            patch.object(frappe, "session", frappe._dict(user=actor)),
            patch.object(frappe, "throw", side_effect=fail),
            patch("dinext_dms.access._", side_effect=lambda text: text),
            patch("dinext_dms.access.document_allowed", return_value=True) as editable,
            patch.object(approvals, "is_outcome_review", return_value=False),
            patch.object(approvals, "verify_snapshot") as verify,
        ):
            approvals.validate_vote(record, c.WITHDRAWN)
            editable.assert_called_once_with(parent, actor, "edit", allow_deleted=False, revision=record)
            verify.assert_called_once_with(parent, record)
            editable.return_value = False
            with self.assertRaises(frappe.PermissionError):
                approvals.validate_vote(record, c.WITHDRAWN)
            verify.assert_called_once()

    def test_missing_submit_permission_prevents_changing_a_readable_working_revision(self):
        parent = frappe._dict(name="document")
        parent[c.WORKING] = "revision"
        record = frappe._dict(name="revision", document="document", docstatus=0, workflow_state=c.DRAFT)

        def check(permtype):
            if permtype == "submit":
                raise frappe.PermissionError("Submit is required")

        record.check_permission = Mock(side_effect=check)
        with (
            patch.object(revisions, "require_revision") as access,
            patch.object(approvals, "approval_route") as choose,
            self.assertRaises(frappe.PermissionError),
        ):
            revisions.prepare_direct_submit(parent, record)
        access.assert_called_once_with(record, parent=parent)
        choose.assert_not_called()
        self.assertEqual((record.docstatus, record.workflow_state, record.sealed_at), (0, c.DRAFT, None))
