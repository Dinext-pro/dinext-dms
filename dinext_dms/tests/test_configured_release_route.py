from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_dms import approvals, constants as c, workflow_setup


class TestConfiguredReleaseRoute(TestCase):
    def route(self):
        states = [
            frappe._dict(state=name, doc_status="0", update_field="approval_outcome" if outcome else None,
                         update_value=outcome)
            for name, outcome in [
                ("Intake", None), ("Counsel", None), ("Director", None),
                ("Signed", "Approved"), ("Authorized with notes", "Approved"), ("Returned", "Rejected"),
            ]
        ]
        transitions = [
            frappe._dict(state=source, next_state=target, action=label, allowed=role,
                         custom_transition_uuid=str(i))
            for i, (source, target, label, role) in enumerate([
                ("Intake", "Counsel", "Send for legal opinion", "Author"),
                ("Counsel", "Director", "Countersign", "Lawyer"),
                ("Director", "Signed", "Sign", "Director"),
                ("Director", "Authorized with notes", "Sign with notes", "Director"),
                ("Director", "Returned", "Return", "Director"),
            ])
        ]
        return frappe._dict(name="Legal route", states=states, transitions=transitions, workflow_state_field="workflow_state")

    def test_custom_stages_roles_and_two_positive_outcomes(self):
        route = self.route()
        approvals.validate_outcome_route(route)
        self.assertTrue(approvals.outcome_workflow(route))
        self.assertEqual(approvals.state_outcome(route, "Authorized with notes"), c.APPROVED)
        self.assertIsNone(approvals.state_outcome(route, "Counsel"))

    def test_invalid_final_names_state_in_error(self):
        for state_idx, changes in [(3, {"doc_status": "1"}), (4, {"update_value": ""}),
                                   (1, {"update_field": "approval_outcome", "update_value": "Approved"})]:
            route = self.route()
            state = route.states[state_idx]
            state.update(changes)
            with self.subTest(state=state.state), self.assertRaisesRegex(frappe.ValidationError, state.state):
                approvals.validate_outcome_route(route)

    @patch.object(workflow_setup, "frappe")
    def test_installer_records_outcomes_as_standard_workflow_updates(self, db):
        db.db.exists.side_effect = lambda doctype, name: doctype != "Workflow"
        workflow_setup.create_approval_workflow("Sample", category="Synthetic")
        route = db.get_doc.call_args.args[0]
        self.assertEqual({s["state"]: s.get("update_value") for s in route["states"] if s.get("update_field")},
                         {c.APPROVED: c.APPROVED, c.REJECTED: c.REJECTED, c.WITHDRAWN: c.WITHDRAWN})
        self.assertTrue(all(s["doc_status"] == "0" for s in route["states"]))
