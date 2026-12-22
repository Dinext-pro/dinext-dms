from unittest import TestCase
from unittest.mock import call, patch

from frappe import _dict, safe_eval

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

    @patch.object(workflow_setup, "frappe")
    def test_acknowledgment_route_runs_on_the_effective_submitted_revision(self, frappe):
        frappe.db.exists.side_effect = lambda doctype, name: doctype != "Workflow"
        frappe.get_all.return_value = [1, 20]

        workflow_setup.configure_acknowledgment_route()

        route = frappe.get_doc.call_args.args[0]
        self.assertEqual(route["document_type"], c.REVISION)
        self.assertEqual(route["workflow_state_field"], c.ACK_STATE)
        self.assertEqual({row["doc_status"] for row in route["states"]}, {"1"})
        self.assertEqual(route["custom_selection_order"], 30)
        condition = route["custom_activation_condition"]
        effective = _dict(docstatus=1, publication_status="Effective", acknowledgment_state=None, ack_requested=1)
        frappe.db.get_value.return_value = "Ready to circulate"
        globals_ = {"frappe": frappe}
        self.assertTrue(safe_eval(condition, globals_, {"doc": effective}))
        self.assertFalse(safe_eval(condition, globals_, {"doc": _dict(effective, ack_requested=0)}))
        for status in (0, 2):
            self.assertFalse(safe_eval(condition, globals_, {"doc": _dict(effective, docstatus=status)}))
        for state, selected in (("Ready to circulate", True), ("Custom completed state", False)):
            with self.subTest(state=state):
                self.assertEqual(safe_eval(condition, globals_, {"doc": _dict(effective, acknowledgment_state=state)}),
                                 selected)
        self.assertEqual(route["transitions"][-1]["custom_parallel_approval_policy"], "All")

    @patch.object(workflow_setup, "frappe")
    def test_assigned_route_uses_saved_membership_for_both_review_decisions(self, frappe):
        frappe.db.exists.side_effect = lambda doctype, name: doctype != "Workflow"
        frappe.db.get_values.return_value = []
        frappe.get_all.return_value = []

        workflow_setup.configure_approval_route()

        routes = {
            config["workflow_name"]: config
            for (config,), _ in frappe.get_doc.call_args_list
            if config.get("doctype") == "Workflow"
        }
        name = "Dinext Document Revision Assigned Approvers"
        self.assertIn(name, routes)
        route = routes[name]
        self.assertEqual(route["is_active"], 1)
        self.assertEqual(route["custom_selection_order"], 1)
        doc = _dict(
            owner="author@example.test",
            docstatus=0,
            review_requested=1,
            assigned_approvers=[{"user": "first@example.test"}, {"user": "second@example.test"}],
        )
        activation = route["custom_activation_condition"]
        self.assertTrue(safe_eval(activation, {}, {"doc": doc}))
        for invalid in ({"assigned_approvers": []}, {"review_requested": 0}, {"docstatus": 1}):
            self.assertFalse(safe_eval(activation, {}, {"doc": _dict(doc, **invalid)}))

        transitions = {row["action"]: row for row in route["transitions"]}
        self.assertEqual(transitions[c.APPROVE_ACTION]["custom_parallel_approval_policy"], "All")
        self.assertEqual(transitions[c.REJECT_ACTION]["custom_comment_is_required"], 1)
        for action in (c.APPROVE_ACTION, c.REJECT_ACTION):
            with self.subTest(action=action):
                transition = transitions[action]
                self.assertEqual(transition["allowed"], "All")
                self.assertEqual(transition["allow_self_approval"], 0)
                for actor, allowed in (
                    ("first@example.test", True),
                    ("second@example.test", True),
                    ("irst@example.test", False),
                    ("other@example.test", False),
                    ("author@example.test", False),
                ):
                    globals_ = {"frappe": _dict(session=_dict(user=actor))}
                    self.assertEqual(safe_eval(transition["condition"], globals_, {"doc": doc}), allowed)
        for action in (c.REQUEST_REVIEW, c.WITHDRAW_ACTION):
            self.assertEqual(transitions[action]["allowed"], c.EDITOR)
            globals_ = {"frappe": _dict(session=_dict(user=doc.owner))}
            self.assertTrue(safe_eval(transitions[action]["condition"], globals_, {"doc": doc}))
            globals_["frappe"].session.user = "other-editor@example.test"
            self.assertFalse(safe_eval(transitions[action]["condition"], globals_, {"doc": doc}))
        self.assertEqual(
            {
                row["state"]: row["update_value"]
                for row in route["states"]
                if row.get("update_field") == "approval_outcome"
            },
            {c.APPROVED: c.APPROVED, c.REJECTED: c.REJECTED, c.WITHDRAWN: c.WITHDRAWN},
        )

    @patch.object(workflow_setup, "frappe")
    def test_provisioning_moves_only_consecutive_revision_routes_and_preserves_versions(self, frappe):
        frappe.db.exists.side_effect = lambda doctype, name: doctype != "Workflow"
        frappe.db.get_values.return_value = [(1, "First"), (2, "Second"), (4, "Keep fourth")]
        frappe.get_all.return_value = []

        workflow_setup.configure_approval_route()

        frappe.db.get_values.assert_called_once_with(
            "Workflow",
            {"document_type": c.REVISION},
            ["custom_selection_order", "name"],
            for_update=True,
        )
        self.assertEqual(
            frappe.db.set_value.call_args_list,
            [
                call("Workflow", "Second", "custom_selection_order", 3, update_modified=False),
                call("Workflow", "First", "custom_selection_order", 2, update_modified=False),
            ],
        )

    @patch.object(workflow_setup, "frappe")
    def test_provisioning_preserves_existing_assigned_route(self, frappe):
        frappe.db.exists.return_value = True
        frappe.get_all.return_value = [1, 2, 7]

        workflow_setup.configure_approval_route()

        frappe.db.set_value.assert_not_called()
        frappe.get_doc.assert_not_called()
