from unittest import TestCase
from unittest.mock import patch

from dinext_dms import constants as c
from dinext_dms import workflow_setup


class TestWorkflowSetup(TestCase):
    @patch.object(workflow_setup, "frappe")
    def test_approval_route_marks_preparation_and_alternate_outcomes_optional(self, frappe):
        frappe.db.exists.side_effect = lambda doctype, name: doctype != "Workflow"

        workflow_setup.create_controlled_workflow("DMS Acceptance All", category="Controlled")

        route = frappe.get_doc.call_args.args[0]
        self.assertEqual(
            {row["state"] for row in route["states"] if row.get("is_optional_state")},
            {c.DRAFT, c.REJECTED, c.WITHDRAWN},
        )

    @patch.object(workflow_setup, "frappe")
    def test_acknowledgment_route_marks_only_the_unrequested_state_optional(self, frappe):
        frappe.db.exists.side_effect = lambda doctype, name: doctype != "Workflow"
        frappe.get_all.return_value = []

        workflow_setup.configure_acknowledgment_route()

        route = frappe.get_doc.call_args.args[0]
        self.assertEqual(
            {row["state"] for row in route["states"] if row.get("is_optional_state")},
            {c.ACK_READY},
        )
