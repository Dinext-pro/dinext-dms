from unittest.mock import patch

import frappe
from frappe.custom.doctype.property_setter.property_setter import make_property_setter
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, nowdate

from dinext_common.workflow_approval.scenarios import service
from dinext_dms import api, approvals, console, constants as c
from dinext_dms.document_fields import FIELD_VERSION_RULES, NEW_REVISION
from dinext_dms.ingestion import ingest
from dinext_dms.release import activate_revision
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, CONTROLLED_CATEGORY, READER, seed


class TestWorkflowRequests(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed()
        frappe.db.savepoint("workflow_requests")

    def tearDown(self):
        frappe.set_user("Administrator")
        frappe.db.rollback(save_point="workflow_requests")
        frappe.clear_cache(doctype=c.REVISION)
        frappe.clear_document_cache("Workflow", "DMS Acceptance All")

    def _draft(self, category=CONTROLLED_CATEGORY, *, document=None, date=None):
        frappe.set_user(AUTHOR)
        return ingest(
            title="DMS workflow requests", filename="requests.txt", content=b"Synthetic workflow request",
            company=COMPANY if not document else None, category=category if not document else None,
            document=document, operation_id=frappe.generate_hash(length=20),
            field_values={c.EFFECTIVE_DATE: date} if date else None,
        )

    def _fields(self, draft):
        return console.get_revision_fields(draft.document, draft.name)

    def _edit(self, draft, changes, *, expected=None):
        return console.edit_document(draft.document, draft.name, changes, expected or self._fields(draft)["stamp"])

    def _context(self, draft):
        return service.get_context(draft.reload())

    def test_review_is_prepared_editable_and_cancelled_until_start(self):
        draft = self._draft()
        self.assertFalse(self._context(draft)["process_id"])
        with self.assertRaisesRegex(frappe.ValidationError, "Save the review request"):
            api.request_review(draft.name, frappe.generate_hash(length=20))
        self._edit(draft, {c.REVIEW_REQUESTED: 1})
        context = self._context(draft)
        self.assertEqual(context["process_status"], "Prepared")
        self.assertFalse(draft.sealed_at)
        self.assertTrue(self._fields(draft)["workflow_diagram_available"])
        self.assertIn(c.REVIEW_REQUESTED, self._fields(draft)["editable"])
        self.assertTrue(console.get_document(draft.document)["working"]["can_request_review"])
        with self.assertRaises(approvals.ApprovalRouteChanged):
            api.submit_revision(draft.name, frappe.generate_hash(length=20))

        self._edit(draft, {c.REVIEW_REQUESTED: 0})
        self.assertFalse(self._context(draft)["process_id"])
        self.assertEqual(frappe.db.get_value(service.PROCESS, context["process_id"], "status"), "Cancelled")
        self.assertFalse(frappe.db.exists("Workflow Task", {"workflow_process": context["process_id"], "status": "Working"}))
        self.assertFalse(self._fields(draft)["workflow_diagram_available"])
        self.assertTrue(console.get_document(draft.document)["working"]["can_submit"])
        with self.assertRaisesRegex(frappe.ValidationError, "Save the review request"):
            api.request_review(draft.name, frappe.generate_hash(length=20), expected_workflow=context["workflow"])

    def test_configured_initial_state_keeps_the_prepared_revision_editable(self):
        from dinext_dms.workflow_setup import _ensure_workflow_records

        state = "DMS Draft Ready for Review"
        _ensure_workflow_records((state,), ())
        route = frappe.get_doc("Workflow", "DMS Acceptance All")
        route.states[0].state = state
        for transition in route.transitions:
            if transition.state == c.DRAFT:
                transition.state = state
        route.save()

        draft = self._draft()
        self._edit(draft, {c.REVIEW_REQUESTED: 1})
        self.assertEqual(draft.reload().workflow_state, state)
        self.assertEqual(self._context(draft)["process_status"], "Prepared")
        self.assertIn(c.REVIEW_REQUESTED, self._fields(draft)["editable"])
        self.assertTrue(console.get_document(draft.document)["working"]["can_request_review"])

        self._edit(draft, {c.REVIEW_REQUESTED: 0})
        self.assertEqual(draft.reload().workflow_state, c.DRAFT)
        self.assertFalse(self._context(draft)["process_id"])
        self.assertTrue(console.get_document(draft.document)["working"]["can_submit"])

        self._edit(draft, {c.REVIEW_REQUESTED: 1})
        api.request_review(draft.name, frappe.generate_hash(length=20))
        self.assertEqual(self._context(draft)["process_status"], "Running")
        self.assertEqual(draft.reload().workflow_state, c.PENDING)

    def test_submit_stays_available_when_saved_review_has_no_route(self):
        draft = self._draft(ARCHIVE_CATEGORY)
        self._edit(draft, {c.REVIEW_REQUESTED: 1})
        self.assertFalse(self._context(draft)["process_id"])
        self.assertTrue(console.get_document(draft.document)["working"]["can_submit"])
        api.submit_revision(draft.name, frappe.generate_hash(length=20))
        self.assertEqual(draft.reload().docstatus, 1)

    def test_request_permissions_and_stale_start(self):
        draft = self._draft()
        self._edit(draft, {c.REVIEW_REQUESTED: 1})
        previous = self._fields(draft)["stamp"]
        api.request_review(draft.name, frappe.generate_hash(length=20))
        self.assertEqual(self._context(draft)["process_status"], "Running")
        self.assertTrue(draft.sealed_at)
        with self.assertRaises(frappe.TimestampMismatchError):
            self._edit(draft, {c.REVIEW_REQUESTED: 0}, expected=previous)
        with self.assertRaises(frappe.PermissionError):
            self._edit(draft, {c.REVIEW_REQUESTED: 0})

        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            self._edit(draft, {c.ACK_REQUESTED: 1}, expected=previous)

    def test_acknowledgment_is_prepared_only_on_effective_revision(self):
        draft = self._draft(ARCHIVE_CATEGORY, date=add_days(nowdate(), 2))
        self._edit(draft, {c.ACK_REQUESTED: 1})
        self.assertFalse(self._context(draft)["process_id"])
        api.submit_revision(draft.name, frappe.generate_hash(length=20))
        self.assertEqual(draft.reload().publication_status, c.AWAITING_EFFECTIVE_DATE)
        self.assertFalse(self._context(draft)["process_id"])
        frappe.set_user("Administrator")
        with patch("dinext_dms.release.is_due", return_value=True):
            self.assertTrue(activate_revision(draft.name))
        self.assertEqual(self._context(draft)["process_status"], "Prepared")
        frappe.set_user(AUTHOR)
        self.assertIn(c.ACK_REQUESTED, self._fields(draft)["editable"])
        initial_process = self._context(draft)["process_id"]
        self._edit(draft, {c.ACK_REQUESTED: 0})
        self.assertFalse(self._context(draft)["process_id"])
        self.assertEqual(frappe.db.get_value(service.PROCESS, initial_process, "status"), "Cancelled")
        self._edit(draft, {c.ACK_REQUESTED: 1})
        self.assertEqual(self._context(draft)["process_status"], "Prepared")
        self.assertEqual(draft.docstatus, 1)

    def test_defaults_and_version_rules_are_read_from_settings(self):
        for value in ("0", "1"):
            frappe.set_user("Administrator")
            for name in c.WORKFLOW_REQUEST_FIELDS:
                make_property_setter(c.REVISION, name, "default", value, "Text")
            draft = self._draft()
            self.assertEqual(self._fields(draft)["values"][c.REVIEW_REQUESTED], int(value))
            self.assertEqual(self._fields(draft)["values"][c.ACK_REQUESTED], int(value))
            self.assertEqual(bool(self._context(draft)["process_id"]), value == "1")

        draft = self._draft(ARCHIVE_CATEGORY)
        api.submit_revision(draft.name, frappe.generate_hash(length=20))
        stamp = self._fields(draft)["stamp"]
        frappe.set_user("Administrator")
        settings = frappe.get_doc(c.SETTINGS, c.SETTINGS)
        row = next(row for row in settings.get(FIELD_VERSION_RULES) if row.fieldname == c.ACK_REQUESTED)
        row.mode = NEW_REVISION
        settings.save()
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.TimestampMismatchError):
            self._edit(draft, {c.ACK_REQUESTED: 0}, expected=stamp)
        result = self._edit(draft, {c.ACK_REQUESTED: 0})
        self.assertNotEqual(result["revision"], draft.name)
        self.assertTrue(draft.reload().ack_requested)
        self.assertFalse(frappe.db.get_value(c.REVISION, result["revision"], c.ACK_REQUESTED))
        self.assertEqual(frappe.db.get_value(c.REVISION, result["revision"], c.REVIEW_REQUESTED), 1)
