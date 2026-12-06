from contextlib import nullcontext
from datetime import datetime, timezone
from html import unescape
from unittest.mock import patch

import frappe
from dinext_common.workflow_approval.api import vote
from dinext_common.workflow_approval.permissions import _has_source_read_permission
from frappe.tests.utils import FrappeTestCase

from dinext_dms import api, approvals, catalog, console, link_permissions
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import read_original, register_archive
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
                        approvals.request_review(rev.name, self.request_id())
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
        with self.assertRaises(approvals.ApprovalRouteChanged):
            api.submit_revision(rev.name, self.request_id())
        approvals.request_review(rev.name, self.request_id())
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
        approvals.request_review(rev.name, self.request_id())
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
        approvals.request_review(rev.name, self.request_id())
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
        approvals.request_review(next_rev.name, self.request_id())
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
        requested = approvals.request_review(original.name, self.request_id())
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
        approvals.request_review(next_revision.name, self.request_id())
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
        approvals.request_review(successor.name, self.request_id())
        self._vote(successor.name, REVIEWER_1)
        self._vote(successor.name, REVIEWER_2)
        self.assertEqual(frappe.db.get_value(c.REVISION, successor.name, "docstatus"), 1)

    def test_independent_acknowledgment_continues_on_superseded_revision(self):
        from dinext_common.workflow_approval.api import get_personal_queue
        from dinext_dms.acknowledgment import DOCTYPE, start
        from dinext_dms.trash import move_to_trash

        self._grant_acknowledgment_role()
        first = self.make_revision(number=self.request_id())
        api.submit_revision(first.name, self.request_id())
        self.assertFalse(frappe.db.exists(DOCTYPE, {"revision": first.name}))
        operation = self.request_id()
        source = start(first.name, operation)["name"]
        self.assertEqual(start(first.name, operation)["name"], source)
        with self.assertRaises(frappe.ValidationError):
            move_to_trash(first.document)

        def open_task(user):
            return frappe.db.get_value("Workflow Task", {
                "reference_doctype": DOCTYPE, "reference_name": source,
                "status": "Working", "round_status": "Open", "approver": user,
            })

        frappe.set_user(REVIEWER_1)
        vote(open_task(REVIEWER_1), action=c.ACK_CONFIRM, request_id=self.request_id())
        second = self.make_revision(document=first.document, number=first.document_number)
        api.submit_revision(second.name, self.request_id())
        self.assertEqual((first.reload().docstatus, first.publication_status), (2, c.SUPERSEDED))

        reviewer_task = open_task(REVIEWER_2)
        frappe.set_user(REVIEWER_2)
        self.assertIn(source, [
            task.reference_name for task in get_personal_queue({"reference_doctype": DOCTYPE})
        ])
        old, = console.list_documents({"my_approvals": True, "query": first.document_number})["items"]
        self.assertEqual(old["action_revision"], first.name)
        sidebar, = console.get_revision_actions(first.document, first.name)
        self.assertEqual(sidebar["task_name"], reviewer_task)

        task = frappe.get_doc("Workflow Task", reviewer_task)
        notice = frappe.get_doc(DOCTYPE, source)
        with self.assertRaises(frappe.PermissionError):
            notice.save(ignore_permissions=True)
        link = approvals.acknowledgment_digest_item(task, notice, REVIEWER_2)["link"]
        self.assertIn(f"?document={first.document}&revision={first.name}", link)
        frappe.set_user("Administrator")
        frappe.db.delete("Has Role", {"parent": REVIEWER_2, "role": c.READER})
        frappe.clear_cache(user=REVIEWER_2)
        frappe.set_user(REVIEWER_2)
        self.assertNotIn(source, [
            row.reference_name for row in get_personal_queue({"reference_doctype": DOCTYPE})
        ])
        self.assertFalse(approvals.acknowledgment_digest_item(task, notice, REVIEWER_2))
        with self.assertRaises(frappe.PermissionError):
            vote(reviewer_task, action=c.ACK_CONFIRM, request_id=self.request_id())
        frappe.set_user("Administrator")
        frappe.get_doc("User", REVIEWER_2).append("roles", {"role": c.READER}).db_insert()
        frappe.clear_cache(user=REVIEWER_2)

        frappe.set_user(REVIEWER_2)
        self.assertTrue(vote(reviewer_task, action=c.ACK_CONFIRM, request_id=self.request_id())["transitioned"])
        self.assertEqual(notice.reload().get(c.ACK_STATE), c.ACK_COMPLETED)
        self.assertEqual((first.reload().docstatus, first.publication_status), (2, c.SUPERSEDED))
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, first.document, c.EFFECTIVE), second.name)

    def test_started_legacy_acknowledgment_keeps_its_tasks_and_history(self):
        from dinext_common.workflow_approval.scenarios import service
        from dinext_dms.tests.fixtures import create_configured_acknowledgment

        category = self._workflow_test_category()
        for name in frappe.get_all("Workflow", filters={
            "document_type": c.REVISION, "workflow_state_field": c.ACK_STATE, "is_active": 1,
        }, pluck="name"):
            route = frappe.get_doc("Workflow", name)
            route.custom_activation_condition = f"({route.custom_activation_condition or 'True'}) and doc.category != {category!r}"
            route.save()
            self.addCleanup(frappe.clear_document_cache, "Workflow", name)
        route = create_configured_acknowledgment(
            "DMS Legacy Notice " + self.request_id(), category, c.ACKNOWLEDGER,
            next_selection_order(), c.ACK_COMPLETED, legacy=True,
        )
        self.addCleanup(frappe.clear_document_cache, "Workflow", route.name)
        self._grant_acknowledgment_role(REVIEWER_1, REVIEWER_2, READER)
        self.addCleanup(frappe.clear_cache, user=READER)
        first = self.make_revision(category=category)
        api.submit_revision(first.name, self.request_id())
        first.reload()
        context = service.get_context(first)
        self.assertEqual((context["workflow"], context["state"]), (route.name, "Notice prepared"))
        with self.assertRaises(frappe.PermissionError):
            self._vote(first.name, AUTHOR, "Issue notices")
        # Reproduce the pinned context of an acknowledgment already started on the old application.
        service.pin_process(first, context["process_id"])
        self.assertTrue(self._vote(first.name, AUTHOR, "Issue notices")["transitioned"])

        first_vote = self._vote(first.name, REVIEWER_1, "Record reading")
        self.assertFalse(first_vote["transitioned"])
        second = self.make_revision(document=first.document)
        api.submit_revision(second.name, self.request_id())
        self.assertEqual((first.reload().docstatus, first.publication_status), (2, c.SUPERSEDED))
        task = frappe.get_doc("Workflow Task", first_vote["task"])
        self.assertEqual((task.status, task.action, task.approver), ("Completed", "Record reading", REVIEWER_1))
        self.assertFalse(frappe.db.exists("Workflow Task", {
            "reference_doctype": c.REVISION, "reference_name": first.name, "status": "Working", "round_status": "Open",
        }))

    def test_configured_acknowledgment_pins_tasks_and_rechecks_recipients(self):
        from dinext_common.workflow_approval import acting, notifications
        from dinext_common.workflow_approval.scenarios.service import get_context
        from dinext_common.workflow_approval.engine import WorkflowDomainRollbackError
        from dinext_dms.acknowledgment import DOCTYPE, start as begin_acknowledgment
        from dinext_dms.tests.fixtures import create_configured_acknowledgment
        from dinext_dms.trash import _workflow_task
        from dinext_dms.workflow_setup import _action, _ensure_workflow_records

        run = self.request_id()
        category = self._workflow_test_category()
        for name in frappe.get_all("Workflow", filters={
            "document_type": DOCTYPE, "workflow_state_field": c.ACK_STATE, "is_active": 1,
        }, pluck="name"):
            # The synthetic category has its own acknowledgment route, including its terminal state.
            route = frappe.get_doc("Workflow", name)
            route.custom_activation_condition = f"({route.custom_activation_condition or 'True'}) and doc.category != {category!r}"
            route.save()
            self.addCleanup(frappe.clear_document_cache, "Workflow", name)
        role = frappe.get_doc({"doctype": "Role", "role_name": "DMS Notice " + run}).insert().name

        def grant_notice_role(user):
            frappe.get_doc("User", user).append("roles", {"role": role}).db_insert()
            frappe.clear_cache(user=user)
            self.addCleanup(frappe.clear_cache, user=user)

        grant_notice_role(RESTRICTED)
        reading, training, done = ("Read the policy", "Confirm training", "Receipt filed")
        start, confirm, finish = ("Issue notices", "Record reading", "Record training")
        workflow = create_configured_acknowledgment(
            "DMS Notice " + run, category, role, next_selection_order(DOCTYPE), done,
        )
        alternate = "Verify reading as supervisor"
        _ensure_workflow_records((), (alternate,))
        workflow.append("transitions", _action(
            reading, alternate, training, c.APPROVER, condition=f"frappe.session.user == {REVIEWER_1!r}",
        ))
        workflow.save()
        first = self.make_revision(category=category, number=run)
        api.submit_revision(first.name, self.request_id())
        first.reload()
        self.assertFalse(frappe.db.exists(DOCTYPE, {"revision": first.name}))
        self.assertFalse(_workflow_task(first.document, [first], active=True))
        self.assertNotIn(first.name, catalog._personal_approval_revisions({first.name}))
        options = console.get_document(first.document)["effective"]["acknowledgment_transitions"]
        self.assertIn(start, [row["action"] for row in options])
        with self.assertRaisesRegex(frappe.ValidationError, "No assigned users"):
            begin_acknowledgment(first.name, self.request_id())
        self.assertFalse(frappe.db.exists(DOCTYPE, {"revision": first.name}))
        grant_notice_role(READER)
        grant_notice_role(REVIEWER_1)
        source = frappe.get_doc(DOCTYPE, begin_acknowledgment(first.name, self.request_id())["name"])
        self.assertFalse(frappe.db.exists("Workflow Task", {
            "reference_name": source.name, "workflow_state": reading, "approver": RESTRICTED,
        }))
        self.assertTrue(_workflow_task(first.document, [first], active=True))
        process = get_context(source)["process_id"]
        frappe.set_user("Administrator")
        # A different selection for new records must not move a running process or discard its votes.
        workflow.custom_activation_condition = "False"
        workflow.save()
        frappe.db.delete("Has Role", {"parent": REVIEWER_1, "role": c.APPROVER})
        frappe.clear_cache(user=REVIEWER_1)
        for user in (READER, REVIEWER_1):
            frappe.set_user(user)
            card = console.get_document(first.document)["effective"]
            action, = card["approval_actions"]
            self.assertEqual((action["action"], action["next_state"], action["comment_is_required"]),
                             (confirm, training, True))
            row, = console.list_documents({"query": first.document})["items"]
            self.assertEqual(row["action_revision"], first.name)
            row, = console.list_documents({"query": first.document, "my_approvals": True})["items"]
            self.assertEqual(row["action_revision"], first.name)
        task = frappe.get_doc("Workflow Task", action["task_name"])
        item = approvals.acknowledgment_digest_item(task, source, REVIEWER_1)
        self.assertIn(f"?document={first.document}&revision={first.name}", item["link"])
        self.assertFalse(approvals.acknowledgment_email_permission(task, source, READER))
        # Both choices share a destination, but only the configured recipient's action survives.
        with self.assertRaises(WorkflowDomainRollbackError):
            self._vote(source.name, REVIEWER_1, alternate, doctype=DOCTYPE)
        self.assertEqual(task.reload().status, "Working")
        with self.assertRaises(frappe.ValidationError):
            self._vote(source.name, REVIEWER_1, confirm, comment="", doctype=DOCTYPE)
        self.assertEqual(task.reload().status, "Working")
        with acting.use(acting.Performer(AUTHOR, REVIEWER_1)):
            partial = self._vote(source.name, REVIEWER_1, confirm, comment="Read on behalf of the recipient",
                                 doctype=DOCTYPE)
        self.assertFalse(partial["transitioned"])
        task.reload()
        self.assertEqual((task.status, task.performed_by, task.performed_as), ("Completed", AUTHOR, REVIEWER_1))
        self.assertFalse(approvals.acknowledgment_digest_item(task, source, REVIEWER_1))
        self.assertNotIn(first.name, catalog._personal_approval_revisions({first.name}))
        self.assertTrue(self._vote(source.name, READER, confirm, doctype=DOCTYPE)["transitioned"])
        self.assertEqual(get_context(source.reload())["process_id"], process)

        frappe.set_user(READER)
        action, = console.get_document(first.document)["effective"]["approval_actions"]
        self.assertEqual(action["action"], finish)
        last = frappe.get_doc("Workflow Task", action["task_name"])
        self.assertTrue(notifications.recipient_can_read(last, source, READER))
        frappe.set_user("Administrator")
        frappe.db.delete("Has Role", {"parent": READER, "role": role})
        frappe.clear_cache(user=READER)
        frappe.set_user(READER)
        self.assertFalse(notifications.recipient_can_read(last, source, READER))
        self.assertFalse(approvals.acknowledgment_digest_item(last, source, READER))
        self.assertFalse(console.get_document(first.document)["effective"].get("approval_actions"))
        self.assertNotIn(first.name, catalog._personal_approval_revisions({first.name}))
        with self.assertRaises(frappe.PermissionError):
            self._vote(source.name, READER, finish, doctype=DOCTYPE)
        frappe.get_doc("User", READER).append("roles", {"role": role}).db_insert()
        frappe.clear_cache(user=READER)
        self.assertTrue(self._vote(source.name, READER, finish, doctype=DOCTYPE)["transitioned"])
        self.assertEqual((source.reload().get(c.ACK_STATE), first.reload().docstatus), (done, 1))
        self.assertEqual(frappe.db.get_value("Workflow Process", process, "status"), "Completed")
        self.assertFalse(approvals.acknowledgment_digest_item(last, source, READER))
        self.assertFalse(_workflow_task(first.document, [first], active=True))

    def test_acknowledgment_does_not_offer_an_unassignable_start(self):
        from dinext_dms.acknowledgment import DOCTYPE, start

        self._grant_acknowledgment_role()
        first = self.make_revision(number=self.request_id())
        api.submit_revision(first.name, self.request_id())

        frappe.set_user("Administrator")
        effective = console.get_document(first.document)["effective"]
        self.assertFalse(effective.get("acknowledgment_transitions"))
        self.assertTrue(effective.get("routing_error"))
        tasks = {"reference_doctype": DOCTYPE}
        task_count = frappe.db.count("Workflow Task", tasks)
        with self.assertRaisesRegex(frappe.ValidationError, "cannot receive a task"):
            start(first.name, self.request_id())
        self.assertFalse(frappe.db.exists(DOCTYPE, {"revision": first.name}))
        self.assertEqual(frappe.db.count("Workflow Task", tasks), task_count)

        frappe.set_user(AUTHOR)
        effective = console.get_document(first.document)["effective"]
        transition, = effective["acknowledgment_transitions"]
        self.assertEqual(transition["action"], c.ACK_START)
        source = start(first.name, self.request_id(),
                       expected_workflow=effective["acknowledgment_workflow"],
                       transition_uuid=transition["transition_uuid"])["name"]
        self.assertTrue(frappe.db.exists("Workflow Task", dict(
            tasks, reference_name=source, approver=REVIEWER_1, status="Working",
        )))

    def test_acknowledgment_respects_a_start_assigned_through_all(self):
        from dinext_dms.acknowledgment import DOCTYPE, start

        self._grant_acknowledgment_role()
        revision = self.make_revision(number=self.request_id())
        api.submit_revision(revision.name, self.request_id())

        frappe.set_user("Administrator")
        route = frappe.get_doc("Workflow", INDEPENDENT_ACKNOWLEDGMENT)
        transition = next(row for row in route.transitions if row.state == route.states[0].state)
        frappe.db.set_value(transition.doctype, transition.name, {
            "allowed": "All", "condition": "doc.owner == frappe.session.user",
        })
        frappe.clear_document_cache("Workflow", route.name)

        action, = console.get_document(revision.document)["effective"]["acknowledgment_transitions"]
        source = start(revision.name, self.request_id(), expected_workflow=route.name,
                       transition_uuid=action["transition_uuid"])["name"]
        self.assertEqual(frappe.db.get_value(DOCTYPE, source, c.ACK_STATE), c.ACK_PENDING)
        self.assertTrue(frappe.db.exists("Workflow Task", {
            "reference_doctype": DOCTYPE, "reference_name": source,
            "workflow_state": route.states[0].state, "performed_as": "Administrator", "status": "Completed",
        }))

    def test_acknowledgment_rejects_an_empty_eligible_group(self):
        from frappe.utils.user import get_users_with_role
        from dinext_dms.acknowledgment import DOCTYPE

        first = self.make_revision(controlled=True)
        approvals.request_review(first.name, self.request_id())
        self._vote(first.name, REVIEWER_1)
        self._vote(first.name, REVIEWER_2)
        with patch("dinext_common.workflow_approval.engine.get_users_with_role",
                   side_effect=lambda role: [] if role == c.ACKNOWLEDGER else get_users_with_role(role)):
            with self.assertRaisesRegex(frappe.ValidationError, "No assigned users"):
                self._start_acknowledgment(first.name)
        self.assertFalse(frappe.db.exists(DOCTYPE, {"revision": first.name}))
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
        with patch("dinext_dms.approvals._require_route"):
            approvals.request_review(first.name, self.request_id())
        self.assertTrue(frappe.db.exists("Workflow Task", {"reference_name": first.name, "workflow": legacy}))
        self._vote(first.name, REVIEWER_1)

        frappe.set_user("Administrator")
        frappe.db.set_value("Workflow", legacy, "is_active", 0, update_modified=False)
        frappe.clear_document_cache("Workflow", legacy)
        create_controlled_workflow(
            f"DMS With Submit {self.request_id()}", category, selection_order=next_selection_order(),
        )
        second = self.make_revision(category=category, controlled=True)
        approvals.request_review(second.name, self.request_id())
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
        self.assertEqual(catalog.detail(draft.document)["working"]["review_workflow"], first)

        frappe.set_user("Administrator")
        with self.assertRaises(approvals.ApprovalRouteChanged):
            api.submit_revision(draft.name, self.request_id())
        with self.assertRaises(approvals.ApprovalRouteChanged):
            frappe.get_doc(c.REVISION, draft.name).submit()
        frappe.db.set_value("Workflow", first, "custom_activation_condition", condition + " and doc.company == 'Elsewhere'")
        frappe.set_user(AUTHOR)
        with self.assertRaises(approvals.ApprovalRouteChanged):
            approvals.request_review(draft.name, self.request_id(), expected_workflow=first)
        self.assertEqual(catalog.detail(draft.document)["working"]["review_workflow"], second)

        frappe.set_user("Administrator")
        frappe.db.set_value("Workflow", first, "custom_activation_condition", condition + " and (1 / 0)")
        with self.assertRaises(frappe.ValidationError):
            api.submit_revision(draft.name, self.request_id())
        self.assertEqual(frappe.db.get_value(c.REVISION, draft.name, "workflow_state"), c.DRAFT)
        self.assertFalse(frappe.db.get_value(c.DOCUMENT, draft.document, c.EFFECTIVE))
        self.assertFalse(frappe.db.exists(
            "Workflow Task", {"reference_doctype": c.REVISION, "reference_name": draft.name},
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
        approvals.request_review(revision.name, self.request_id())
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
        approvals.request_review(revision.name, self.request_id())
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
        revision = self.make_revision(controlled=True)
        approvals.request_review(revision.name, self.request_id())
        frappe.set_user("Administrator")
        frappe.db.delete("Has Role", {"parent": REVIEWER_1, "role": c.APPROVER})
        user = frappe.get_doc("User", REVIEWER_1)
        user.append("roles", {"role": c.EDITOR}).db_insert()
        frappe.clear_cache(user=REVIEWER_1)
        for actor, expected in ((AUTHOR, {c.WITHDRAWN}), (REVIEWER_1, set())):
            with self.subTest(actor=actor):
                frappe.set_user(actor)
                actions = console.get_document(revision.document)["working"]["approval_actions"]
                self.assertEqual({action["next_state"] for action in actions}, expected)
                self.assertEqual(revision.name in catalog._personal_approval_revisions({revision.name}), bool(expected))
                self.assertEqual(revision.name in catalog._personal_approval_revisions(), bool(expected))

    def test_direct_link_keeps_actions_beyond_the_workflow_batch_limit(self):
        from dinext_common.workflow_approval.api import MAX_BULK_DOCUMENTS, get_my_source_transitions

        revision = self.make_revision(controlled=True)
        approvals.request_review(revision.name, self.request_id())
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
        approvals.request_review(pending.name, self.request_id())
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
        result = vote(task, action=c.APPROVE_ACTION, request_id=self.request_id())
        self.assertEqual(result["status"], "Completed")
        self.assertEqual(
            frappe.db.get_value("Workflow Task", task, ["performed_by", "performed_as"]),
            ("Administrator", REVIEWER_1),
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
        with patch("dinext_common.workflow_approval.scenarios.service.select_workflow", return_value=None):
            with self.assertRaises(frappe.ValidationError):
                approvals.request_review(revision.name, self.request_id())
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
        from dinext_dms.acknowledgment import start

        frappe.set_user(AUTHOR)
        return start(revision, self.request_id())["name"]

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
