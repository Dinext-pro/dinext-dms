from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from dinext_dms import constants as c
from dinext_dms.route_cutover import _check_selection, _condition, _proposals, run
from dinext_dms.workflow_setup import DEFAULT_ACKNOWLEDGMENT


class TestRouteCutover(TestCase):
    categories = {"Filing": "Archive", "Contract's": "Controlled", "Manual": "Controlled"}

    def test_preserves_boolean_scope_and_quotes_category_names(self):
        source = "(doc.management_mode == 'Controlled' and doc.company == 'North') or doc.title == 'Always'"
        condition = _condition(source, self.categories)
        for category, mode in self.categories.items():
            for company in ("North", "South"):
                for title in ("Regular", "Always"):
                    before = frappe._dict(category=category, management_mode=mode, company=company, title=title)
                    after = frappe._dict(before, management_mode=None)
                    self.assertEqual(frappe.safe_eval(source, None, {"doc": before}),
                                     frappe.safe_eval(condition, None, {"doc": after}))

    @patch("dinext_common.workflow_approval.scenarios.metadata._", str)
    def test_unrecognized_mode_reads_and_invalid_syntax_fail(self):
        for expr in ("doc.management_mode != 'Controlled'", "doc.management_mode == 'Unknown'",
                     "doc.get('management_mode')", "doc.get(doc.title)", "doc['management_' + 'mode']",
                     "doc.custom_dinext_mode", "doc.category =="):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                _condition(expr, self.categories)

    def test_acknowledgment_keeps_custom_predicates(self):
        expr = "doc.docstatus == 1 and doc.workflow_state == 'Approved' and doc.company == 'North'"
        new = _condition(expr, self.categories, acknowledgment=True)
        for state, status, company, expected in (
            ("Approved", 1, "North", True), ("Submitted", 1, "North", True),
            ("Registered", 1, "North", False), ("Submitted", 0, "North", False),
            ("Submitted", 1, "South", False),
        ):
            self.assertEqual(frappe.safe_eval(new, None, {"doc": frappe._dict(
                workflow_state=state, docstatus=status, company=company)}), expected)
        self.assertEqual(_condition(expr, self.categories), expr)

    def test_apply_requires_explicit_boolean(self):
        for value in ("false", "true", 1, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run(value)

    def test_compares_priority_fallback_and_direct_with_real_selector(self):
        def route(name, condition, order, field="workflow_state"):
            return frappe._dict(name=name, custom_activation_condition=condition,
                                custom_selection_order=order, workflow_state_field=field, transitions=[],
                                states=[frappe._dict(state=c.APPROVED, doc_status="1")])

        prefix = "doc.docstatus == 0 and doc.review_requested == 1 and doc.management_mode == 'Controlled'"
        active = [route("Priority", prefix + " and doc.category == 'Manual'", 2),
                  route("Fallback", prefix, 27), route(DEFAULT_ACKNOWLEDGMENT,
                  "doc.docstatus == 1 and doc.workflow_state == 'Approved'", 37, c.ACK_STATE)]

        def selection(routes):
            with patch("frappe.db", Mock()) as db, patch("frappe.copy_doc", side_effect=lambda r: FakeRoute(r)):
                db.exists.return_value = False
                return _proposals(routes, self.categories)

        proposed, changes = selection(active)
        with patch("frappe.get_all", return_value=[]), patch("frappe.model.workflow.get_workflow_safe_globals",
                                                              return_value={}):
            report = _check_selection(active, proposed, changes, self.categories)
            self.assertEqual({row["before"] for row in report["comparisons"]},
                             {None, "Priority", "Fallback", DEFAULT_ACKNOWLEDGMENT})
            with self.assertRaisesRegex(ValueError, "Workflow selection changed"):
                _check_selection(active, proposed[1:], changes, self.categories)


class FakeRoute(frappe._dict):
    def set(self, key, value):
        self[key] = value
