from contextlib import nullcontext
from datetime import datetime, timezone
from html import unescape
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import frappe
from dinext_common.workflow_approval.api import apply_workflow, vote
from dinext_common.workflow_approval.permissions import _has_source_read_permission
from frappe import client
from frappe.tests.utils import FrappeTestCase
from frappe.utils import getdate
from werkzeug.wrappers import Request, Response

from dinext_dms import api, approvals, catalog, console, link_permissions
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import read_original, register_archive
from dinext_dms.tests.fixtures import set_workflow_request, start_review, workflow_vote_actor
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
from dinext_dms.workflow_setup import (
    DEFAULT_APPROVAL,
    INDEPENDENT_ACKNOWLEDGMENT,
    configure_acknowledgment_route,
    configure_approval_route,
    create_controlled_workflow,
    next_selection_order,
)


class TestDocumentUseCases(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed()
        frappe.db.savepoint("dms_case")

    def tearDown(self):
        frappe.set_user("Administrator")
        frappe.db.rollback(save_point="dms_case")
        for user in (AUTHOR, REVIEWER_1, REVIEWER_2):
            frappe.clear_cache(user=user)
        for workflow in (DEFAULT_APPROVAL, INDEPENDENT_ACKNOWLEDGMENT):
            frappe.clear_document_cache("Workflow", workflow)

    def make_revision(
        self,
        *,
        document=None,
        content=b"Dinext archive acceptance",
        number="A-100",
        controlled=False,
        operation=None,
        category=None,
        effective_date=None,
    ):
        frappe.set_user(AUTHOR)
        return ingest(
            title="Acceptance agreement" if controlled else "Acceptance scan",
            document_number=number,
            operation_id=operation or self.request_id(),
            field_values={c.EFFECTIVE_DATE: str(effective_date)} if effective_date else None,
            filename="acceptance.txt",
            content=content,
            document=document,
            company=COMPANY if not document else None,
            category=(category or (CONTROLLED_CATEGORY if controlled else ARCHIVE_CATEGORY)) if not document else None,
        )

    def request_id(self):
        return frappe.generate_hash(length=25)

    def test_direct_submission_access_and_replay(self):
        operation = self.request_id()
        draft = self.make_revision(operation=operation)
        self.assertEqual(self.make_revision(operation=operation).name, draft.name)
        with self.assertRaises(frappe.ValidationError):
            self.make_revision(operation=operation, number="different")
        submission = self.request_id()
        published = api.submit_revision(draft.name, submission)
        self.assertEqual(api.submit_revision(draft.name, submission)["name"], draft.name)
        self.assertEqual(published["state"], c.SUBMITTED)
        self.assertEqual(frappe.db.get_value(c.REVISION, draft.name, "docstatus"), 1)
        self.assertEqual(catalog.detail(draft.document)["effective"]["name"], draft.name)
        approval_states = frappe.get_all(
            "Workflow Task", filters={"reference_doctype": c.REVISION, "reference_name": draft.name},
            pluck="workflow_state",
        )
        self.assertFalse({c.DRAFT, c.PENDING, c.APPROVED}.intersection(approval_states))

        frappe.set_user(READER)
        self.assertEqual(api.read_revision(draft.name).get_data(), b"Dinext archive acceptance")
        self.assertFalse(frappe.db.exists("File", draft.original_file))
        version = frappe.get_doc(c.VERSION, draft.source_version_id)
        self.assertFalse(frappe.has_permission(c.VERSION, "read", doc=version))
        with self.assertRaises(frappe.PermissionError):
            frappe.set_user(RESTRICTED)
            api.read_revision(draft.name)

    def test_site_date_matrix_for_direct_and_workflow_confirmation(self):
        from frappe.utils import add_days, getdate

        today = getdate()
        for approval in (False, True):
            for date in (None, add_days(today, -1), today, add_days(today, 1)):
                with self.subTest(approval=approval, date=date):
                    rev = self.make_revision(controlled=approval, number=self.request_id(), effective_date=date)
                    if approval:
                        start_review(rev.name, self.request_id())
                        self._vote(rev.name, REVIEWER_1)
                        self.assertFalse(frappe.db.get_value(c.DOCUMENT, rev.document, c.EFFECTIVE))
                        self._vote(rev.name, REVIEWER_2)
                    else:
                        key = self.request_id()
                        api.submit_revision(rev.name, key)
                        api.submit_revision(rev.name, key)
                    rev.reload()
                    due = not date or date <= today
                    self.assertEqual(rev.docstatus, int(due))
                    self.assertEqual(rev.publication_status, c.EFFECTIVE_STATUS if due else c.AWAITING_EFFECTIVE_DATE)
                    self.assertEqual(str(rev.effective_date or ""), str(date or ""))
                    self.assertEqual(rev.approval_outcome or "", c.APPROVED if approval else "")
                    self.assertEqual(frappe.db.get_value(c.DOCUMENT, rev.document, c.EFFECTIVE) or None,
                                     rev.name if due else None)

    def test_direct_retry_is_scoped_to_the_authorized_registrar_without_granting_read(self):
        from frappe.utils import add_days, getdate

        rev = self.make_revision(effective_date=add_days(getdate(), 1))
        frappe.set_user("Administrator")
        user = frappe.get_doc("User", REVIEWER_1)
        role = user.append("roles", {"role": c.REGISTRAR})
        role.db_insert()
        frappe.clear_cache(user=REVIEWER_1)
        frappe.set_user(REVIEWER_1)
        operation = self.request_id()
        self.assertEqual(api.submit_revision(rev.name, operation)["state"], c.AWAITING_EFFECTIVE_DATE)
        self.assertEqual(api.submit_revision(rev.name, operation)["state"], c.AWAITING_EFFECTIVE_DATE)
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(rev.name)
        frappe.set_user(REVIEWER_2)
        with self.assertRaises(frappe.PermissionError):
            api.submit_revision(rev.name, operation)
        frappe.set_user("Administrator")
        frappe.db.delete("Has Role", {"name": role.name})
        frappe.clear_cache(user=REVIEWER_1)
        frappe.set_user(REVIEWER_1)
        with self.assertRaises(frappe.PermissionError):
            api.submit_revision(rev.name, operation)

    def test_erasing_all_outcomes_mid_round_cannot_publish_via_legacy_state_name(self):
        from frappe.utils import add_days, getdate

        category = self._workflow_test_category()
        route = create_controlled_workflow(f"DMS-LOCAL-DEMO Outcome {self.request_id()}", category,
                                           selection_order=next_selection_order())
        workflow = frappe.get_doc("Workflow", route)
        workflow.custom_activation_condition += " and doc.publication_status == 'In Review'"
        workflow.save()
        rev = self.make_revision(category=category, controlled=True, effective_date=add_days(getdate(), 1))
        set_workflow_request(rev, c.REVIEW_REQUESTED)
        with self.assertRaises(approvals.ApprovalRouteChanged):
            api.submit_revision(rev.name, self.request_id())
        start_review(rev.name, self.request_id())
        self._vote(rev.name, REVIEWER_1)
        self.assertEqual(rev.reload().publication_status, c.RELEASE_IN_REVIEW)
        frappe.set_user("Administrator")
        workflow = frappe.get_doc("Workflow", route)
        for row in workflow.states:
            row.update_field = None
            row.update_value = None
        workflow.save()
        with self.assertRaises(frappe.ValidationError):
            self._vote(rev.name, REVIEWER_2)
        self.assertFalse(rev.reload().approval_outcome)
        self.assertEqual((rev.docstatus, rev.publication_status), (0, c.RELEASE_IN_REVIEW))
        self.assertFalse(frappe.db.get_value(c.DOCUMENT, rev.document, c.EFFECTIVE))

    def test_due_revision_is_paused_in_trash_and_activates_after_restore(self):
        from frappe.utils import getdate
        from dinext_dms import release, trash

        previous = self.make_revision(number=self.request_id())
        api.submit_revision(previous.name, self.request_id())
        successor = self.make_revision(document=previous.document, effective_date=getdate())
        with patch.object(release, "is_due", return_value=False):
            api.submit_revision(successor.name, self.request_id())
        trash.move_to_trash(previous.document)
        self.assertFalse(release.activate_revision(successor.name))
        self.assertEqual(previous.reload().docstatus, 1)
        self.assertEqual(successor.reload().publication_status, c.AWAITING_EFFECTIVE_DATE)
        trash.restore(previous.document)
        self.assertTrue(release.activate_revision(successor.name))
        self.assertEqual(previous.reload().superseded_by, successor.name)

    def test_foreign_task_and_revoked_document_read_cannot_record_release_decision(self):
        rev = self.make_revision(controlled=True, number=self.request_id())
        start_review(rev.name, self.request_id())
        task = frappe.db.get_value("Workflow Task", {
            "reference_doctype": c.REVISION, "reference_name": rev.name,
            "approver": REVIEWER_1, "status": "Working",
        })
        self.assertTrue(task)
        frappe.set_user(REVIEWER_2)
        with self.assertRaises(frappe.PermissionError):
            vote(task, action=c.APPROVE_ACTION, request_id=self.request_id())
        frappe.set_user("Administrator")
        frappe.db.set_value(c.DOCUMENT, rev.document, "only_me", 1)
        frappe.clear_document_cache(c.DOCUMENT, rev.document)
        frappe.set_user(REVIEWER_1)
        with self.assertRaises(frappe.PermissionError):
            vote(task, action=c.APPROVE_ACTION, request_id=self.request_id())
        self.assertEqual(frappe.db.get_value("Workflow Task", task, "status"), "Working")
        self.assertFalse(frappe.db.get_value(c.REVISION, rev.name, "approval_outcome"))
        self.assertFalse(frappe.db.get_value(c.DOCUMENT, rev.document, c.EFFECTIVE))

    def test_date_arriving_between_votes_uses_last_voters_site_date(self):
        from frappe.utils import add_days, getdate

        tomorrow = add_days(getdate(), 1)
        rev = self.make_revision(controlled=True, number=self.request_id(), effective_date=tomorrow)
        start_review(rev.name, self.request_id())
        self._vote(rev.name, REVIEWER_1)
        self.assertEqual(rev.reload().docstatus, 0)
        with patch("dinext_dms.release.getdate", side_effect=lambda value=None: getdate(value) if value else tomorrow):
            self._vote(rev.name, REVIEWER_2)
        self.assertEqual(rev.reload().docstatus, 1)
        self.assertEqual(rev.publication_status, c.EFFECTIVE_STATUS)

    def test_worker_failure_rolls_back_the_cancel_and_can_retry_after_route_is_disabled(self):
        from frappe.utils import getdate
        from dinext_dms import release
        from dinext_dms.revisions import snapshot_fields

        category = self._workflow_test_category()
        previous = self.make_revision(category=category, number=self.request_id(), effective_date=getdate())
        api.submit_revision(previous.name, self.request_id())
        document = previous.document
        frappe.set_user("Administrator")
        route = create_controlled_workflow(f"DMS-LOCAL-DEMO Retry {self.request_id()}", category,
                                            selection_order=next_selection_order())
        next_rev = self.make_revision(document=document, number=previous.document_number, effective_date=getdate())
        start_review(next_rev.name, self.request_id())
        self._vote(next_rev.name, REVIEWER_1)
        # Model a final decision on the preceding site day. The real job sees the signed date as due.
        with patch.object(release, "is_due", return_value=False):
            self._vote(next_rev.name, REVIEWER_2)
        next_rev.reload()
        signed = next_rev.content_fingerprint
        self.assertEqual(next_rev.publication_status, c.AWAITING_EFFECTIVE_DATE)
        frappe.set_user(READER)
        self.assertEqual(catalog.detail(document)["effective"]["name"], previous.name)
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(next_rev.name)
        with self.assertRaises(frappe.PermissionError):
            api.discard_draft(next_rev.name)
        with self.assertRaises(frappe.DoesNotExistError):
            console.open_document(document, revision=next_rev.name, sidebar=1)
        self.assertEqual(console.open_document(document, preferred_revision=next_rev.name, sidebar=1)["selected_revision"],
                         previous.name)
        frappe.set_user("Administrator")
        workflow = frappe.get_doc("Workflow", route)
        workflow.is_active = 0
        workflow.save()
        publish = release.publish

        def fail_after_cancel(parent, record):
            if record.name == next_rev.name:
                self.assertEqual(frappe.db.get_value(c.REVISION, previous.name, "docstatus"), 2)
                raise RuntimeError("Synthetic publication failure")
            return publish(parent, record)

        with patch.object(release, "publish", side_effect=fail_after_cancel), patch.object(frappe, "log_error") as errors:
            self.assertFalse(release.process_due_revision(next_rev.name))
        self.assertTrue(any(call.kwargs.get("reference_name") == next_rev.name for call in errors.call_args_list))
        self.assertEqual(previous.reload().docstatus, 1)
        self.assertFalse(previous.superseded_by)
        self.assertEqual(next_rev.reload().docstatus, 0)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, document, c.EFFECTIVE), previous.name)
        self.assertTrue(release.process_due_revision(next_rev.name))
        self.assertFalse(release.process_due_revision(next_rev.name))
        self.assertEqual(next_rev.reload().docstatus, 1)
        self.assertEqual(next_rev.content_fingerprint, signed)
        self.assertEqual(previous.reload().superseded_by, next_rev.name)
        self.assertEqual((previous.docstatus, previous.publication_status), (2, c.SUPERSEDED))
        frappe.set_user(READER)
        self.assertEqual(catalog.detail(document)["effective"]["name"], next_rev.name)
        self.assertEqual(api.read_revision(previous.name).get_data(), b"Dinext archive acceptance")
        frappe.set_user("Administrator")
        evidence = catalog.link(document, "Company", COMPANY, revision=previous.name, relation="Evidence")
        self.assertEqual(frappe.db.get_value(c.REFERENCE, evidence, "revision"), previous.name)
        third = self.make_revision(document=document, number=next_rev.document_number)
        self.assertFalse(snapshot_fields(third).get(c.EFFECTIVE_DATE))

    def test_parallel_approval_publishes_once_and_pins_original(self):
        original = self.make_revision(controlled=True)
        requested = start_review(original.name, self.request_id())
        self.assertEqual(requested.workflow_state, c.PENDING)
        self._vote(original.name, REVIEWER_1)
        self.assertEqual(frappe.db.get_value(c.REVISION, original.name, "docstatus"), 0)
        self.assertFalse(frappe.db.get_value(c.DOCUMENT, original.document, c.EFFECTIVE))
        self._vote(original.name, REVIEWER_2)
        self.assertEqual(frappe.db.get_value(c.REVISION, original.name, "docstatus"), 1)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, original.document, c.EFFECTIVE), original.name)

        next_revision = self.make_revision(document=original.document, controlled=True, number="A-101")
        self.assertEqual(next_revision.original_file, original.original_file)
        self.assertEqual(next_revision.source_version_id, original.source_version_id)
        self.assertNotEqual(next_revision.content_fingerprint, original.content_fingerprint)
        start_review(next_revision.name, self.request_id())
        frappe.set_user(READER)
        self.assertEqual(catalog.detail(original.document)["effective"]["name"], original.name)
        self.assertIsNone(catalog.detail(original.document)["working"])
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(next_revision.name)
        with self.assertRaises(frappe.ValidationError):
            self._vote(next_revision.name, REVIEWER_1, c.REJECT_ACTION, comment=" ")
        self._vote(next_revision.name, REVIEWER_1, c.REJECT_ACTION)
        self.assertEqual(frappe.db.get_value(c.REVISION, next_revision.name, "docstatus"), 0)
        self.assertEqual(frappe.db.get_value(c.REVISION, next_revision.name, "workflow_state"), c.REJECTED)
        self.assertEqual(frappe.db.get_value(c.REVISION, next_revision.name, "review_requested"), 0)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, original.document, c.EFFECTIVE), original.name)
        successor = self.make_revision(document=original.document, controlled=True, number="A-102")
        self.assertEqual(successor.predecessor, next_revision.name)
        start_review(successor.name, self.request_id())
        self._vote(successor.name, REVIEWER_1)
        self._vote(successor.name, REVIEWER_2)
        self.assertEqual(frappe.db.get_value(c.REVISION, successor.name, "docstatus"), 1)

    def test_supersession_cancels_outstanding_acknowledgment_and_preserves_votes(self):
        from dinext_common.workflow_approval.api import get_personal_queue
        from dinext_common.workflow_approval.engine import WorkflowApprovalConflictError
        from dinext_dms.trash import move_to_trash

        self._grant_acknowledgment_role()
        first = self.make_revision(number=self.request_id())
        api.submit_revision(first.name, self.request_id())
        set_workflow_request(first, c.ACK_REQUESTED)
        self.assertEqual(first.reload().get(c.ACK_STATE), c.ACK_READY)
        operation = self.request_id()
        target = {"doctype": c.REVISION, "name": first.name}
        started = apply_workflow(target, c.ACK_START, request_id=operation)
        self.assertTrue(started["transitioned"])
        self.assertEqual(apply_workflow(target, c.ACK_START, request_id=operation), started)
        with self.assertRaises(frappe.ValidationError):
            move_to_trash(first.document)

        def open_task(user):
            return frappe.get_doc("Workflow Task", {
                "reference_doctype": c.REVISION, "reference_name": first.name,
                "status": "Working", "round_status": "Open", "approver": user,
            })

        completed = open_task(REVIEWER_1)
        outstanding = open_task(REVIEWER_2)
        frappe.set_user(REVIEWER_1)
        vote(completed.name, action=c.ACK_CONFIRM, request_id=self.request_id(), comment="Read revision 1")
        self.assertEqual(first.reload().get(c.ACK_STATE), c.ACK_PENDING)
        item = approvals.acknowledgment_digest_item(outstanding, first, REVIEWER_2)
        self.assertIn(f"?document={first.document}&revision={first.name}", item["link"])
        recorded_at = completed.reload().completed_at

        second = self.make_revision(document=first.document, number=first.document_number)
        api.submit_revision(second.name, self.request_id())
        self.assertEqual(
            (first.reload().docstatus, first.publication_status, first.get(c.ACK_STATE)),
            (2, c.SUPERSEDED, c.ACK_PENDING),
        )
        self.assertEqual(
            (completed.reload().status, completed.approver, completed.vote_comment, completed.completed_at),
            ("Completed", REVIEWER_1, "Read revision 1", recorded_at),
        )
        self.assertEqual((outstanding.reload().status, outstanding.round_status), ("Cancelled", "Cancelled"))
        self.assertEqual(frappe.db.get_value("Workflow Process", outstanding.workflow_process, "status"), "Cancelled")
        self.assertFalse(frappe.db.exists("Workflow Action", {"custom_workflow_task": outstanding.name, "status": "Open"}))
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, first.document, c.EFFECTIVE), second.name)
        self.assertFalse(second.reload().get(c.ACK_STATE))

        frappe.set_user(REVIEWER_2)
        self.assertNotIn(first.name, [task.reference_name for task in get_personal_queue({"reference_doctype": c.REVISION})])
        self.assertFalse(console.get_revision_actions(first.document, first.name))
        self.assertFalse(approvals.acknowledgment_digest_item(outstanding, first, REVIEWER_2))
        with self.assertRaises(WorkflowApprovalConflictError):
            vote(outstanding.name, action=c.ACK_CONFIRM, request_id=self.request_id())
        archived = console.open_document(first.document, revision=first.name, sidebar=1)
        self.assertEqual(archived["selected_revision"], first.name)

        self.assertEqual(self._start_acknowledgment(second.name), second.name)
        frappe.set_user(REVIEWER_2)
        row, = console.list_documents({"my_approvals": True, "query": first.document_number})["items"]
        self.assertEqual(row["action_revision"], second.name)

    def test_acknowledgment_retires_revision_tasks_without_a_process(self):
        from dinext_common.workflow_approval.scenarios import service

        self._grant_acknowledgment_role()
        first = self.make_revision(number=self.request_id())
        api.submit_revision(first.name, self.request_id())
        self._start_acknowledgment(first.name)
        process = service.active_process(first.reload())
        task = frappe.get_doc("Workflow Task", {
            "reference_doctype": c.REVISION, "reference_name": first.name,
            "status": "Working", "round_status": "Open", "approver": REVIEWER_1,
        })
        # Model an assignment recorded before Common introduced Workflow Process.
        frappe.db.set_value("Workflow Task", {"workflow_process": process.name}, "workflow_process", None)
        frappe.db.set_value(service.CONTEXT, process.source_key, "active_process", None)

        second = self.make_revision(document=first.document, number=first.document_number)
        api.submit_revision(second.name, self.request_id())

        self.assertEqual(task.reload().status, "Cancelled")
        self.assertEqual(first.reload().get(c.ACK_STATE), c.ACK_PENDING)

    def test_configured_acknowledgment_pins_tasks_and_rechecks_recipients(self):
        from dinext_common.workflow_approval import acting, notifications
        from dinext_common.workflow_approval.engine import WorkflowDomainRollbackError
        from dinext_common.workflow_approval.scenarios.service import get_context
        from dinext_dms.tests.fixtures import create_configured_acknowledgment, first_free_revision_workflow_order
        from dinext_dms.trash import _workflow_task
        from dinext_dms.workflow_setup import _action, _ensure_workflow_records

        run = self.request_id()
        category = self._workflow_test_category()
        role = frappe.get_doc({"doctype": "Role", "role_name": "DMS Notice " + run}).insert().name

        def grant_notice_role(user):
            frappe.get_doc("User", user).append("roles", {"role": role}).db_insert()
            frappe.clear_cache(user=user)
            self.addCleanup(frappe.clear_cache, user=user)

        grant_notice_role(RESTRICTED)
        reading, training, done = ("Read the policy", "Confirm training", "Receipt filed")
        start, confirm, finish = ("Issue notices", "Record reading", "Record training")
        workflow = create_configured_acknowledgment(
            "DMS Notice " + run, category, role, first_free_revision_workflow_order(), done,
        )
        alternate = "Verify reading as supervisor"
        _ensure_workflow_records((), (alternate,))
        workflow.append("transitions", _action(
            reading, alternate, training, c.APPROVER, condition=f"frappe.session.user == {REVIEWER_1!r}",
        ))
        workflow.save()
        self.addCleanup(frappe.clear_document_cache, "Workflow", workflow.name)
        source = self.make_revision(category=category, number=run)
        api.submit_revision(source.name, self.request_id())
        self.assertFalse(_workflow_task(source.document, [source], active=True))
        self.assertNotIn(source.name, catalog._personal_approval_revisions({source.name}))
        action, = console.get_revision_actions(source.document, source.name)
        self.assertEqual(action["action"], start)
        with self.assertRaisesRegex(frappe.ValidationError, "No assigned users"):
            self._vote(source.name, AUTHOR, start)
        self.assertEqual(source.reload().get(c.ACK_STATE), "Notice prepared")

        grant_notice_role(READER)
        grant_notice_role(REVIEWER_1)
        self.assertTrue(self._vote(source.name, AUTHOR, start)["transitioned"])
        self.assertFalse(frappe.db.exists("Workflow Task", {
            "reference_name": source.name, "workflow_state": reading, "approver": RESTRICTED,
        }))
        self.assertTrue(_workflow_task(source.document, [source], active=True))
        process = get_context(source.reload())["process_id"]
        frappe.set_user("Administrator")
        # New selections can change while the current Workflow remains pinned to the revision.
        workflow.custom_activation_condition = "False"
        workflow.save()
        frappe.db.delete("Has Role", {"parent": REVIEWER_1, "role": c.APPROVER})
        frappe.clear_cache(user=REVIEWER_1)
        for user in (READER, REVIEWER_1):
            frappe.set_user(user)
            action, = console.get_revision_actions(source.document, source.name)
            self.assertEqual((action["action"], action["next_state"], action["comment_is_required"]),
                             (confirm, training, True))
            row, = console.list_documents({"query": source.document, "my_approvals": True})["items"]
            self.assertEqual(row["action_revision"], source.name)
        task = frappe.get_doc("Workflow Task", action["task_name"])
        item = approvals.acknowledgment_digest_item(task, source, REVIEWER_1)
        self.assertIn(f"?document={source.document}&revision={source.name}", item["link"])
        self.assertFalse(approvals.workflow_email_permission(task, source, READER))
        # Both choices share a destination. The voter must still have access to the chosen transition.
        with self.assertRaises(WorkflowDomainRollbackError):
            self._vote(source.name, REVIEWER_1, alternate)
        self.assertEqual(task.reload().status, "Working")
        with self.assertRaises(frappe.ValidationError):
            self._vote(source.name, REVIEWER_1, confirm, comment="")
        self.assertEqual(task.reload().status, "Working")
        frappe.set_user("Administrator")
        with workflow_vote_actor(REVIEWER_1, AUTHOR) as actor:
            with acting.use(acting.Performer(actor, REVIEWER_1)):
                partial = self._vote(source.name, REVIEWER_1, confirm, comment="Reading confirmed")
        self.assertFalse(partial["transitioned"])
        task.reload()
        self.assertEqual((task.status, task.performed_by, task.performed_as), ("Completed", actor, REVIEWER_1))
        self.assertFalse(approvals.acknowledgment_digest_item(task, source, REVIEWER_1))
        self.assertNotIn(source.name, catalog._personal_approval_revisions({source.name}))
        self.assertTrue(self._vote(source.name, READER, confirm)["transitioned"])
        self.assertEqual(get_context(source.reload())["process_id"], process)

        action, = console.get_revision_actions(source.document, source.name)
        self.assertEqual(action["action"], finish)
        last = frappe.get_doc("Workflow Task", action["task_name"])
        self.assertTrue(notifications.recipient_can_read(last, source, READER))
        frappe.set_user("Administrator")
        frappe.db.delete("Has Role", {"parent": READER, "role": role})
        frappe.clear_cache(user=READER)
        frappe.set_user(READER)
        self.assertFalse(notifications.recipient_can_read(last, source, READER))
        self.assertFalse(approvals.acknowledgment_digest_item(last, source, READER))
        self.assertFalse(console.get_revision_actions(source.document, source.name))
        self.assertNotIn(source.name, catalog._personal_approval_revisions({source.name}))
        with self.assertRaises(frappe.PermissionError):
            self._vote(source.name, READER, finish)
        frappe.get_doc("User", READER).append("roles", {"role": role}).db_insert()
        frappe.clear_cache(user=READER)
        self.assertTrue(self._vote(source.name, READER, finish)["transitioned"])
        self.assertEqual((source.reload().get(c.ACK_STATE), source.docstatus, source.workflow_state),
                         (done, 1, c.SUBMITTED))
        self.assertEqual(frappe.db.get_value("Workflow Process", process, "status"), "Completed")
        self.assertFalse(approvals.acknowledgment_digest_item(last, source, READER))
        self.assertFalse(_workflow_task(source.document, [source], active=True))
        self.assertFalse(console.get_revision_actions(source.document, source.name))

    def test_acknowledgment_start_requires_the_current_users_assignment(self):
        from dinext_common.workflow_approval.engine import WorkflowApprovalConflictError

        self._grant_acknowledgment_role()
        revision = self.make_revision(number=self.request_id())
        api.submit_revision(revision.name, self.request_id())
        set_workflow_request(revision, c.ACK_REQUESTED)
        for user in (REVIEWER_1, "Administrator"):
            with self.subTest(user=user):
                frappe.set_user(user)
                self.assertFalse(console.get_revision_actions(revision.document, revision.name))
                with self.assertRaises(WorkflowApprovalConflictError):
                    apply_workflow({"doctype": c.REVISION, "name": revision.name}, c.ACK_START, request_id=self.request_id())
                self.assertEqual(revision.reload().get(c.ACK_STATE), c.ACK_READY)

        frappe.set_user(AUTHOR)
        action, = console.get_revision_actions(revision.document, revision.name)
        self.assertEqual(action["action"], c.ACK_START)
        result = vote(action["task_name"], transition_uuid=action["transition_uuid"], request_id=self.request_id())
        self.assertTrue(result["transitioned"])

    def test_acknowledgment_respects_a_configured_start_assigned_through_all(self):
        self._grant_acknowledgment_role()
        frappe.set_user("Administrator")
        route = frappe.get_doc("Workflow", INDEPENDENT_ACKNOWLEDGMENT)
        transition = next(row for row in route.transitions if row.state == route.states[0].state)
        transition.allowed = "All"
        transition.condition = "doc.owner == frappe.session.user"
        route.save()
        revision = self.make_revision(number=self.request_id())
        api.submit_revision(revision.name, self.request_id())
        set_workflow_request(revision, c.ACK_REQUESTED)

        action, = console.get_revision_actions(revision.document, revision.name)
        result = vote(action["task_name"], transition_uuid=action["transition_uuid"], request_id=self.request_id())
        self.assertTrue(result["transitioned"])
        self.assertEqual(revision.reload().get(c.ACK_STATE), c.ACK_PENDING)
        self.assertTrue(frappe.db.exists("Workflow Task", {
            "reference_doctype": c.REVISION, "reference_name": revision.name,
            "workflow_state": route.states[0].state, "performed_as": AUTHOR, "status": "Completed",
        }))

    def test_acknowledgment_rejects_an_empty_eligible_group(self):
        from frappe.utils.user import get_users_with_role

        first = self.make_revision(controlled=True)
        start_review(first.name, self.request_id())
        self._vote(first.name, REVIEWER_1)
        self._vote(first.name, REVIEWER_2)
        with patch("dinext_common.workflow_approval.engine.get_users_with_role",
                   side_effect=lambda role: [] if role == c.ACKNOWLEDGER else get_users_with_role(role)):
            with self.assertRaisesRegex(frappe.ValidationError, "No assigned users"):
                self._start_acknowledgment(first.name)
        self.assertEqual(first.reload().get(c.ACK_STATE), c.ACK_READY)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, first.document, c.EFFECTIVE), first.name)

    def test_legacy_route_finishes_beside_a_new_route(self):
        category = self._workflow_test_category()
        legacy = create_controlled_workflow(
            f"DMS Legacy {self.request_id()}", category, selection_order=next_selection_order(),
        )
        state_name = frappe.db.get_value("Workflow Document State", {"parent": legacy, "state": c.APPROVED})
        frappe.db.set_value("Workflow Document State", state_name, "doc_status", "0")
        frappe.db.set_value("Workflow Document State", {"parent": legacy}, {"update_field": "", "update_value": ""})
        frappe.clear_document_cache("Workflow", legacy)
        first = self.make_revision(category=category, controlled=True)
        set_workflow_request(first, c.REVIEW_REQUESTED)
        # A route already started under the legacy lifecycle had no publication marker.
        frappe.db.set_value(c.REVISION, first.name, "publication_status", None)
        with patch("dinext_dms.approvals._require_route"):
            start_review(first.name, self.request_id())
        self.assertTrue(frappe.db.exists("Workflow Task", {"reference_name": first.name, "workflow": legacy}))
        self._vote(first.name, REVIEWER_1)

        frappe.set_user("Administrator")
        frappe.db.set_value("Workflow", legacy, "is_active", 0, update_modified=False)
        frappe.clear_document_cache("Workflow", legacy)
        create_controlled_workflow(
            f"DMS With Submit {self.request_id()}", category, selection_order=next_selection_order(),
        )
        second = self.make_revision(category=category, controlled=True)
        start_review(second.name, self.request_id())
        self._vote(second.name, REVIEWER_1)
        self._vote(first.name, REVIEWER_2)
        self._vote(second.name, REVIEWER_2)
        first.reload()
        second.reload()
        self.assertEqual((first.workflow_state, first.docstatus), (c.APPROVED, 0))
        self.assertEqual((second.workflow_state, second.docstatus), (c.APPROVED, 1))
        self.assertFalse(first.get(c.ACK_STATE))

    def _workflow_test_category(self):
        return frappe.get_doc({
            "doctype": c.CATEGORY,
            "category_name": f"DMS-LOCAL-DEMO Lifecycle {self.request_id()}",
            "roles_with_access": [{"role": c.READER}],
            "custom_dinext_full_roles": [{"role": c.READER}],
        }).insert().name

    def test_sidebar_escalation_is_an_optional_approval_branch(self):
        from dinext_dms.tests.fixtures import create_ui_escalation_workflow

        name = create_ui_escalation_workflow(
            self._workflow_test_category(), name=f"DMS UI Escalation {self.request_id()}"
        )
        workflow = frappe.get_doc("Workflow", name)
        self.assertEqual(
            {row.state for row in workflow.states if row.is_optional_state},
            {c.DRAFT, c.REJECTED, c.WITHDRAWN, "DMS Escalated Review"},
        )
        self.assertIn(
            (c.PENDING, "DMS Escalate Review", "DMS Escalated Review"),
            {(row.state, row.action, row.next_state) for row in workflow.transitions},
        )

    def test_submit_permission_does_not_expose_a_draft_to_an_unassigned_approver(self):
        record = self.make_revision(controlled=True)
        frappe.set_user(REVIEWER_1)
        self.assertTrue(frappe.permissions.get_role_permissions(c.REVISION, user=REVIEWER_1)["submit"])
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(record.name)
        with self.assertRaises(frappe.PermissionError):
            api.submit_revision(record.name, self.request_id())

    def test_selects_workflow_by_category_and_company_and_rechecks_at_submit(self):
        category = self._workflow_test_category()
        first = create_controlled_workflow(
            f"DMS First {self.request_id()}", category, selection_order=next_selection_order(),
        )
        second = create_controlled_workflow(
            f"DMS Second {self.request_id()}", category, selection_order=next_selection_order(),
        )
        condition = frappe.db.get_value("Workflow", first, "custom_activation_condition")
        frappe.db.set_value("Workflow", first, "custom_activation_condition", condition + f" and doc.company == {COMPANY!r}")
        draft = self.make_revision(category=category, controlled=True)
        set_workflow_request(draft, c.REVIEW_REQUESTED)
        self.assertEqual(catalog.detail(draft.document)["working"]["review_workflow"], first)

        frappe.set_user("Administrator")
        with self.assertRaises(approvals.ApprovalRouteChanged):
            api.submit_revision(draft.name, self.request_id())
        with self.assertRaises(approvals.ApprovalRouteChanged):
            frappe.get_doc(c.REVISION, draft.name).submit()
        frappe.db.set_value("Workflow", first, "custom_activation_condition", condition + " and doc.company == 'Elsewhere'")
        frappe.set_user(AUTHOR)
        with self.assertRaises(approvals.ApprovalRouteChanged):
            start_review(draft.name, self.request_id(), expected_workflow=first)
        self.assertEqual(catalog.detail(draft.document)["working"]["review_workflow"], second)

        frappe.set_user("Administrator")
        frappe.db.set_value("Workflow", first, "custom_activation_condition", condition + " and (1 / 0)")
        with self.assertRaises(frappe.ValidationError):
            api.submit_revision(draft.name, self.request_id())
        self.assertEqual(frappe.db.get_value(c.REVISION, draft.name, "workflow_state"), c.DRAFT)
        self.assertFalse(frappe.db.get_value(c.DOCUMENT, draft.document, c.EFFECTIVE))
        self.assertFalse(frappe.db.exists(
            "Workflow Task", {"reference_doctype": c.REVISION, "reference_name": draft.name,
                              "workflow_state": ("!=", c.DRAFT)},
        ))

    def test_install_defaults_preserve_changed_settings(self):
        frappe.db.set_value("Workflow", INDEPENDENT_ACKNOWLEDGMENT, "custom_group_send_times", "09:30")
        frappe.db.set_value("Email Template", c.ACK_DIGEST, "subject", "Site digest")
        configure_approval_route()
        configure_acknowledgment_route()
        self.assertEqual(frappe.db.get_value("Workflow", INDEPENDENT_ACKNOWLEDGMENT, "custom_group_send_times"), "09:30")
        self.assertEqual(frappe.db.get_value("Email Template", c.ACK_DIGEST, "subject"), "Site digest")

    def test_acknowledgment_email_includes_assigned_author(self):
        from dinext_common.workflow_approval.notifications import notification_transitions

        from dinext_dms.trash import move_to_trash

        self._grant_acknowledgment_role(AUTHOR)
        revision = self.make_revision(controlled=True)
        start_review(revision.name, self.request_id())
        self._vote(revision.name, REVIEWER_1)
        self._vote(revision.name, REVIEWER_2)
        source = self._start_acknowledgment(revision.name)
        task = frappe.get_doc("Workflow Task", {
            "reference_name": source, "workflow_state": c.ACK_PENDING, "approver": AUTHOR,
        })
        self.assertEqual(task.source_owner, AUTHOR)
        self.assertTrue(notification_transitions(task, frappe.get_doc("Workflow", task.workflow)))
        with self.assertRaises(frappe.ValidationError):
            move_to_trash(revision.document)

    def test_acknowledgment_digest_keeps_its_slot_and_rechecks_access_before_send(self):
        from dinext_common.workflow_approval import notifications
        from frappe.email.doctype.email_account.email_account import EmailAccount
        from frappe.email.doctype.email_queue.email_queue import EmailQueue

        self._grant_acknowledgment_role()
        for reviewer, zone in ((REVIEWER_1, "Asia/Tokyo"), (REVIEWER_2, "America/New_York")):
            frappe.db.set_value("User", reviewer, "time_zone", zone)
        revision = self.make_revision(controlled=True, number=self.request_id())
        start_review(revision.name, self.request_id())
        self._vote(revision.name, REVIEWER_1)
        self._vote(revision.name, REVIEWER_2)
        source = self._start_acknowledgment(revision.name)
        second = self.make_revision(number=self.request_id())
        self.assertEqual(api.submit_revision(second.name, self.request_id())["state"], c.SUBMITTED)
        second_source = self._start_acknowledgment(second.name)
        frappe.set_user("Administrator")

        workflow = frappe.get_doc("Workflow", frappe.db.get_value("Workflow Task", {
            "reference_name": source, "workflow_state": c.ACK_PENDING,
            "approver": REVIEWER_1,
        }, "workflow"))
        slots = {}
        utc = timezone.utc
        for reviewer, hour in ((REVIEWER_1, 0), (REVIEWER_2, 14)):
            task = frappe.get_doc("Workflow Task", {
                "reference_name": source, "workflow_state": c.ACK_PENDING, "approver": reviewer,
            })
            action = notifications._workflow_action(task.name)
            slot = notifications._slot_for_action(action, workflow, datetime(2040, 1, 5, 16, tzinfo=utc))
            self.assertEqual(slot, datetime(2040, 1, 5, hour, tzinfo=utc))
            slots[reviewer] = action, slot

        action, slot = slots[REVIEWER_1]
        second_task = frappe.db.get_value("Workflow Task", {
            "reference_name": second_source, "workflow_state": c.ACK_PENDING, "approver": REVIEWER_1,
        })
        self.assertTrue(second_task)
        actions = [action, notifications._workflow_action(second_task)]
        with (
            patch.object(EmailAccount, "find_outgoing", return_value=EmailAccount.create_dummy()),
            patch.object(notifications, "_sendmail_for_user", wraps=notifications._sendmail_for_user) as enqueue,
        ):
            notifications.send_digest(workflow, REVIEWER_1, actions, slot)
            notifications.send_digest(workflow, REVIEWER_1, actions, slot)
        enqueue.assert_called_once()
        message = enqueue.call_args.kwargs["message"]
        self.assertEqual(message.count("<li>"), 2)
        for item in (revision, second):
            self.assertIn(item.document_number, message)
            self.assertIn(item.title, message)
            self.assertIn(f"/app/document-management-console?document={item.document}&revision={item.name}", unescape(message))
        action.reload()
        queue_name = frappe.db.get_value("Email Queue", {"message_id": ("like", action.custom_delivery_key + "%")})
        self.assertTrue(queue_name)
        with (
            patch("dinext_common.workflow_approval.email_queue._committed_permissions", nullcontext),
            patch.object(EmailQueue, "send") as transport,
        ):
            frappe.get_doc("Email Queue", queue_name).send(force_send=True)
        transport.assert_called_once()

        other_action, other_slot = slots[REVIEWER_2]
        frappe.db.delete("Has Role", {"parent": REVIEWER_2, "role": c.READER})
        frappe.clear_cache(user=REVIEWER_2)
        with patch.object(notifications, "_sendmail_for_user") as enqueue:
            notifications.send_digest(workflow, REVIEWER_2, [other_action], other_slot)
        enqueue.assert_not_called()

        frappe.db.delete("Has Role", {"parent": REVIEWER_1, "role": ("in", [c.READER, c.APPROVER, c.ACKNOWLEDGER])})
        frappe.clear_cache(user=REVIEWER_1)
        with (
            patch("dinext_common.workflow_approval.email_queue._committed_permissions", nullcontext),
            patch.object(EmailQueue, "send") as transport,
        ):
            frappe.get_doc("Email Queue", queue_name).send(force_send=True)
        transport.assert_not_called()
        self.assertEqual(frappe.db.get_value("Email Queue", queue_name, "status"), "Error")

    def test_marker_and_sidebar_follow_current_decision_roles(self):
        category = self._workflow_test_category()
        workflow = create_controlled_workflow(
            f"DMS required actions {self.request_id()}", category=category, selection_order=next_selection_order(),
        )
        route = frappe.get_doc("Workflow", workflow)
        self.addCleanup(frappe.clear_document_cache, "Workflow", workflow)
        # The same task offers a required decision and a separate optional action.
        reject = next(row for row in route.transitions if row.next_state == c.REJECTED)
        reject.allowed = c.EDITOR
        reject.condition = f"frappe.session.user == {REVIEWER_1!r}"
        route.save()
        frappe.get_doc("User", REVIEWER_1).add_roles(c.EDITOR)
        revision = self.make_revision(controlled=True, category=category)
        start_review(revision.name, self.request_id())

        def check(expected_actions, required):
            actions = console.get_document(revision.document)["working"]["approval_actions"]
            self.assertEqual({action["next_state"] for action in actions}, expected_actions)
            self.assertEqual(revision.name in catalog._personal_approval_revisions({revision.name}), required)
            self.assertEqual(revision.name in catalog._personal_approval_revisions(), required)
            filters = {"scope": "working", "query": revision.document}
            row, = console.list_documents(filters)["items"]
            self.assertEqual(row.get("action_revision"), revision.name if required else None)
            queue = console.list_documents({**filters, "my_approvals": True})["items"]
            self.assertEqual([row["name"] for row in queue], [revision.name] if required else [])

        check({c.WITHDRAWN}, False)
        frappe.set_user(REVIEWER_1)
        check({c.APPROVED, c.REJECTED}, True)

        frappe.set_user("Administrator")
        frappe.db.delete("Has Role", {"parent": REVIEWER_1, "role": c.APPROVER})
        frappe.clear_cache(user=REVIEWER_1)
        frappe.set_user(REVIEWER_1)
        check({c.REJECTED}, False)

    def test_personal_catalog_chooses_revisions_with_required_approval_or_acknowledgment(self):
        self._grant_acknowledgment_role(AUTHOR, REVIEWER_1)
        published = self.make_revision(controlled=True, number=self.request_id())
        start_review(published.name, self.request_id())
        self._vote(published.name, REVIEWER_1)
        self._vote(published.name, REVIEWER_2)
        self._start_acknowledgment(published.name)
        draft = self.make_revision(document=published.document, controlled=True, number=self.request_id())
        start_review(draft.name, self.request_id())

        filters = {"query": published.document}
        for user, required in ((AUTHOR, [published.name]), (REVIEWER_1, [draft.name, published.name])):
            with self.subTest(user=user):
                frappe.set_user(user)
                row, = console.list_documents(filters)["items"]
                self.assertEqual(row["name"], published.name)
                self.assertEqual(row["action_revision"], required[0])
                self.assertEqual([task.name for task in row["action_revisions"]], required)
                item, = console.list_documents({**filters, "my_approvals": True})["items"]
                self.assertEqual(item["name"], required[0])
                self.assertEqual([task.name for task in item["action_revisions"]], required)

        self._vote(draft.name, REVIEWER_1)
        row, = console.list_documents({**filters, "my_approvals": True})["items"]
        self.assertEqual(row["action_revision"], published.name)
        frappe.set_user(REVIEWER_2)
        row, = console.list_documents({**filters, "my_approvals": True})["items"]
        self.assertEqual(row["action_revision"], draft.name)

    def test_direct_link_keeps_actions_beyond_the_workflow_batch_limit(self):
        from dinext_common.workflow_approval.api import MAX_BULK_DOCUMENTS, get_my_source_transitions

        revision = self.make_revision(controlled=True)
        start_review(revision.name, self.request_id())
        frappe.set_user(REVIEWER_1)
        detail = catalog.detail(revision.document)
        older = [{"name": f"history-{index}"} for index in range(MAX_BULK_DOCUMENTS)]
        detail["history"] = older + detail["history"]
        with (
            patch.object(catalog, "detail", return_value=detail),
            patch("dinext_common.workflow_approval.api.get_my_source_transitions", wraps=get_my_source_transitions) as batches,
        ):
            result = console.get_document(revision.document)
        self.assertEqual([len(call.args[1]) for call in batches.call_args_list], [MAX_BULK_DOCUMENTS, 1])
        self.assertEqual(result["working"]["name"], revision.name)
        self.assertTrue(result["working"]["approval_actions"])

    def test_my_approvals_view_uses_live_assignments_and_filters(self):
        original = self.make_revision(controlled=True, number=self.request_id())
        start_review(original.name, self.request_id())
        self._vote(original.name, REVIEWER_1)
        self._vote(original.name, REVIEWER_2)

        number = self.request_id()
        pending = self.make_revision(document=original.document, controlled=True, number=number)
        start_review(pending.name, self.request_id())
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
        self.assertEqual(actions["Approve"]["action"], c.APPROVE_ACTION)
        self.assertEqual(actions["Approve"]["next_state"], c.APPROVED)
        self.assertFalse(actions["Approve"]["comment_is_required"])
        self.assertEqual(actions["Reject"]["action"], c.REJECT_ACTION)
        self.assertEqual(actions["Reject"]["next_state"], c.REJECTED)
        self.assertTrue(actions["Reject"]["comment_is_required"])
        self.assertNotEqual(actions["Approve"]["transition_uuid"], actions["Reject"]["transition_uuid"])
        view = console.save_saved_view("My active approvals", filters)
        saved_filters = next(row["filters"] for row in console.list_saved_views() if row["name"] == view["name"])
        self.assertTrue(saved_filters["my_approvals"])
        with patch.object(catalog, "_personal_approval_revisions", wraps=catalog._personal_approval_revisions) as queue:
            items = console.list_documents(saved_filters)["items"]
        queue.assert_called_once_with({pending.name})
        self.assertEqual([item["name"] for item in items], [pending.name])
        legacy_scope = console.list_documents({**saved_filters, "scope": "archive"})
        self.assertEqual([item["name"] for item in legacy_scope["items"]], [pending.name])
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

    def test_switched_session_uses_effective_permissions_and_records_both_identities(self):
        pending = self.make_revision(controlled=True, number=self.request_id())
        start_review(pending.name, self.request_id())
        tasks = frappe.get_all(
            "Workflow Task",
            filters={"reference_name": pending.name, "status": "Working"},
            fields=["name", "approver"],
        )
        task_by_approver = {row.approver: row.name for row in tasks}
        filters = {"my_approvals": True, "query": pending.document_number}

        frappe.set_user(REVIEWER_1)
        row, = console.list_documents(filters)["items"]
        self.assertEqual(row["action_revision"], pending.name)
        direct_actions = console.get_document(pending.document)["working"]["approval_actions"]
        self.assertIn(task_by_approver[REVIEWER_1], [action["task_name"] for action in direct_actions])
        self.assertEqual(console.get_revision_actions(pending.document, pending.name), direct_actions)

        frappe.set_user(READER)
        frappe.session.data.impersonated_by = "Administrator"
        self.assertEqual(console.list_documents(filters)["items"], [])
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(pending.name)

        frappe.set_user(REVIEWER_1)
        frappe.session.data.impersonated_by = "Administrator"
        row, = console.list_documents(filters)["items"]
        self.assertEqual(row["action_revision"], pending.name)
        self.assertEqual(console.get_document(pending.document)["working"]["approval_actions"], direct_actions)
        self.assertEqual(console.get_revision_actions(pending.document, pending.name), direct_actions)
        with self.assertRaises(frappe.PermissionError):
            vote(task_by_approver[REVIEWER_2], action=c.APPROVE_ACTION, request_id=self.request_id())

        task = task_by_approver[REVIEWER_1]
        frappe.set_user("Administrator")
        with workflow_vote_actor(REVIEWER_1, "Administrator") as actor:
            frappe.set_user(REVIEWER_1)
            if actor != REVIEWER_1:
                frappe.session.data.impersonated_by = actor
            result = vote(task, action=c.APPROVE_ACTION, request_id=self.request_id())
        self.assertEqual(result["status"], "Completed")
        self.assertEqual(
            frappe.db.get_value("Workflow Task", task, ["performed_by", "performed_as"]),
            (actor, REVIEWER_1),
        )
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
        self.assertEqual(frappe.get_list(c.REVISION, filters=query, pluck="name"), [])
        self.assertEqual(link_permissions.search_link(c.REVISION, revision.name, ignore_user_permissions=True), [])
        for doctype, name in ((c.REVISION, revision.name), (c.DOCUMENT, revision.document)):
            with self.assertRaises(frappe.PermissionError):
                link_permissions.validate_link(doctype, name, ["name"])
            with self.assertRaises(frappe.PermissionError):
                link_permissions.get_link_title(doctype, name)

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
        self.assertEqual(link_permissions.validate_link(c.REVISION, revision.name).name, revision.name)

    def test_identical_bytes_in_separate_documents_have_independent_files(self):
        first = self.make_revision()
        second = self.make_revision()
        self.assertEqual(first.original_sha256, second.original_sha256)
        self.assertNotEqual(first.original_file, second.original_file)
        from dinext_dms.storage import _blob_path

        paths = [_blob_path(row.source_version_id, "original", row.original_sha256) for row in (first, second)]
        self.assertNotEqual(*paths)
        self.assertEqual(read_original(first), read_original(second))

    def test_native_rows_preserve_current_and_historical_originals(self):
        first = self.make_revision(content=b"First edition")
        register_archive(first.name, self.request_id())
        latest = self.make_revision(document=first.document, content=b"Latest edition")
        register_archive(latest.name, self.request_id())
        parent = frappe.get_doc(c.DOCUMENT, first.document)
        self.assertEqual(parent.get("versions"), [])
        old_row, latest_row = parent.get("custom_dinext_versions")
        self.assertEqual((old_row.doctype, old_row.version_number), ("Document Version", "1"))
        self.assertEqual((old_row.name, latest_row.name), (first.source_version_id, latest.source_version_id))
        self.assertEqual(
            (getdate(old_row.release_date), getdate(latest_row.release_date)),
            (getdate(first.creation), getdate(latest.creation)),
        )
        self.assertEqual(old_row.file_size, len(b"First edition"))
        self.assertFalse(frappe.db.exists("File", {"attached_to_doctype": c.VERSION, "attached_to_name": old_row.name}))

        attachment = urlsplit(old_row.attachment)
        self.assertEqual(attachment.path, "/api/method/dinext_dms.api.read_revision")
        params = dict(parse_qsl(attachment.query))
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(**params)
        self.assertEqual(api.read_revision(first.name, **params).get_data(), b"First edition")
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(latest.name, **params)
        self.assertEqual(api.read_revision(latest.name).get_data(), b"Latest edition")

    def test_shared_blob_keeps_each_revision_access_check(self):
        published = self.make_revision()
        register_archive(published.name, self.request_id())
        working = self.make_revision(document=published.document, number="Working edition")
        parent = frappe.get_doc(c.DOCUMENT, published.document)
        self.assertEqual(working.source_version_id, published.source_version_id)
        self.assertEqual([row.name for row in parent.get("custom_dinext_versions")], [published.source_version_id])
        frappe.set_user(READER)
        self.assertEqual(api.read_revision(published.name).get_data(), b"Dinext archive acceptance")
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(working.name, source_version_id=published.source_version_id)

    def test_standard_interfaces_hide_the_native_managed_version(self):
        from document_management.frappe_document_management.page.document_management_console import (
            document_management_console as native,
        )

        from dinext_dms import document_desk, versions

        revision = self.make_revision()
        register_archive(revision.name, self.request_id())
        child = frappe.get_doc(c.VERSION, revision.source_version_id)
        for user in (READER, "Administrator"):
            with self.subTest(user=user):
                frappe.set_user(user)
                with self.assertRaises(frappe.PermissionError):
                    document_desk.client_get(c.VERSION, child.name, parent=c.DOCUMENT)
                self.assertEqual(frappe.get_list(
                    c.VERSION, filters={"name": child.name}, parent_doctype=c.DOCUMENT, pluck="name",
                ), [])
                self.assertEqual(client.get_list(
                    c.DOCUMENT, filters={"name": revision.document},
                    fields=["name", '`tabDocument Version`.`ocr_content` as version_text'],
                ), [])
                with self.assertRaises(frappe.DoesNotExistError):
                    native.download_document_file(revision.document, version_name=child.name)
                with self.assertRaises(frappe.DoesNotExistError):
                    native.render_document_pdf_page(revision.document, version_name=child.name)
                for path in (
                    f"/api/resource/Document%20Version/{child.name}",
                    f"/api/v1/resource/Document%20Version/{child.name}",
                    f"/api/v2/document/Document%20Version/{child.name}/copy",
                ):
                    with self.assertRaises(frappe.PermissionError):
                        versions.guard_native_version_request(Request.from_values(path=path))

        response = Response(frappe.as_json({"data": child.as_dict()}), mimetype="application/json")
        versions.redact_version_response(None, response)
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(child.name, response.get_data(as_text=True))

        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        response = Response(frappe.as_json({"data": parent.as_dict()}), mimetype="application/json")
        versions.redact_version_response(None, response)
        self.assertNotIn("custom_dinext_versions", response.get_json()["data"])

        child.ocr_content = "Attempted overwrite"
        with self.assertRaises(frappe.PermissionError):
            child.save()

    def test_native_standalone_upload_accepts_bytes_already_stored_for_dms(self):
        from document_management.frappe_document_management.page.document_management_console import (
            document_management_console as native,
        )

        content = self.request_id().encode()
        managed = self.make_revision(content=content)
        frappe.set_user("Administrator")
        standalone = native.create_document_from_bytes("standalone.txt", content, title="Autonomous document")
        parent = frappe.get_doc(c.DOCUMENT, standalone["docname"])
        row, = parent.versions
        self.assertEqual(row.file_checksum, managed.original_sha256)
        self.assertEqual(row.name, standalone["version_name"])
        self.assertEqual(parent.get("custom_dinext_versions"), [])
        self.assertEqual(native.get_document_versions(parent.name)[0]["name"], row.name)
        projection, = client.get_list(
            c.DOCUMENT, filters={"name": parent.name},
            fields=["name", '`tabDocument Version`.`attachment` as version_attachment'],
        )
        self.assertEqual(projection.get("version_attachment"), row.attachment)
        self.assertEqual(api.read_revision(managed.name).get_data(), content)

    def test_standard_archive_audits_each_private_blob_once(self):
        from dinext_dms.storage import _blob_path

        frappe.set_user("Administrator")
        method = (
            "document_management.frappe_document_management.utils.archive_sanity.run_document_archive_sanity_check"
        )
        audit = frappe.get_attr(frappe.override_whitelisted_method(method))
        count_before = audit()["versions_checked"]
        revision = self.make_revision(content=b"Archived evidence")
        register_archive(revision.name, self.request_id())
        frappe.set_user("Administrator")

        healthy = audit()
        self.assertEqual(healthy["versions_checked"], count_before + 1)
        self.assertEqual([issue["code"] for issue in healthy["issues"] if (
            issue.get("version") == revision.source_version_id or issue.get("revision") == revision.name
        )], [])

        path = _blob_path(revision.source_version_id, "original", revision.original_sha256)
        original = path.read_bytes()
        try:
            path.write_bytes(b"Damaged archived evidence")
            damaged = audit()
        finally:
            path.write_bytes(original)
        self.assertIn(
            "managed_file_integrity",
            {issue["code"] for issue in damaged["issues"] if issue.get("version") == revision.source_version_id},
        )

    def test_scheduled_archive_job_keeps_common_follow_routing(self):
        from frappe.core.doctype.scheduled_job_type.scheduled_job_type import ScheduledJobType

        entry = "document_management.frappe_document_management.utils.archive_sanity.scheduled_archive_sanity_check"
        archive_job = frappe.get_doc({"doctype": "Scheduled Job Type", "method": entry, "server_script": None})
        follow = "frappe.desk.form.document_follow.send_daily_updates"
        follow_job = frappe.get_doc({"doctype": "Scheduled Job Type", "method": follow, "server_script": None})
        with patch.object(ScheduledJobType, "execute", lambda job: job.method):
            self.assertEqual(archive_job.execute(), "dinext_dms.archive_audit.scheduled_archive_sanity_check")
            self.assertEqual(follow_job.execute(), "dinext_common.document_follow.send_daily_updates")
        self.assertEqual(archive_job.method, entry)
        self.assertEqual(follow_job.method, follow)

    def test_publication_failure_keeps_the_previous_effective_revision(self):
        first = self.make_revision(controlled=True)
        start_review(first.name, self.request_id())
        self._vote(first.name, REVIEWER_1)
        self._vote(first.name, REVIEWER_2)
        second = self.make_revision(document=first.document, controlled=True, content=b"New material")
        start_review(second.name, self.request_id())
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
                "custom_dinext_full_roles": [{"role": c.READER}],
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
        with patch("dinext_common.workflow_approval.scenarios.service.select_workflow", return_value=None):
            with self.assertRaises(frappe.ValidationError):
                start_review(revision.name, self.request_id())
        revision.reload()
        self.assertEqual(revision.workflow_state, c.DRAFT)
        self.assertFalse(revision.sealed_at)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, revision.document, c.WORKING), revision.name)

    def _grant_acknowledgment_role(self, *users):
        for reviewer in users or (REVIEWER_1, REVIEWER_2):
            user = frappe.get_doc("User", reviewer)
            # Keep the test role change inside its transaction without saving unrelated User fields.
            if not any(row.role == c.ACKNOWLEDGER for row in user.roles):
                user.append("roles", {"role": c.ACKNOWLEDGER}).db_insert()
                frappe.clear_cache(user=reviewer)

    def _start_acknowledgment(self, revision):
        frappe.set_user(AUTHOR)
        set_workflow_request(revision, c.ACK_REQUESTED)
        result = apply_workflow({"doctype": c.REVISION, "name": revision}, c.ACK_START, request_id=self.request_id())
        self.assertTrue(result["transitioned"])
        return result["reference_name"]

    def _vote(self, revision, user, action=c.APPROVE_ACTION, *, comment="Decision for acceptance", doctype=c.REVISION):
        frappe.set_user(user)
        name = frappe.db.get_value(
            "Workflow Task",
            {
                "reference_doctype": doctype,
                "reference_name": revision,
                "approver": user,
                "status": "Working",
            },
            "name",
        )
        self.assertTrue(name, "Approval must appear in the existing queue")
        return vote(name, action=action, request_id=self.request_id(), comment=comment)
