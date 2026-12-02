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


class TestReleaseCutover(TestCase):
    def legacy_route(self):
        return FakeRoute(
            name="Custom category", workflow_state_field="workflow_state", custom_selection_order=7,
            custom_activation_condition="doc.review_requested == 1 and doc.category == 'Manual'",
            states=[frappe._dict(state=s, doc_status=str(int(s == c.APPROVED))) for s in (
                c.DRAFT, "Supervisor Review", c.APPROVED, c.REJECTED,
            )],
            transitions=[frappe._dict(state=a, next_state=b, action="Custom action", allowed="Quality Manager")
                         for a, b in [(c.DRAFT, "Supervisor Review"), ("Supervisor Review", c.APPROVED),
                                      ("Supervisor Review", c.REJECTED)]],
        )

    def proposals(self, routes):
        from copy import deepcopy
        from dinext_dms import route_cutover

        with patch("frappe.db", Mock()) as db, patch("frappe.copy_doc", side_effect=deepcopy):
            db.exists.return_value = False
            return route_cutover._release_proposals(routes)

    def test_clones_decisions_preserving_pinned_workflow_roles_and_custom_stages(self):
        old = self.legacy_route()
        [new], changes = self.proposals([old])
        self.assertEqual(changes[old.name], new)
        self.assertEqual(new.custom_activation_condition, old.custom_activation_condition)
        self.assertEqual(new.custom_selection_order, old.custom_selection_order)
        self.assertEqual(new.transitions, old.transitions)
        self.assertEqual([row.get("update_value") for row in new.states], [None, None, c.APPROVED, c.REJECTED])
        self.assertEqual([row.doc_status for row in new.states], ["0"] * 4)
        self.assertEqual(old.states[2].doc_status, "1")
        self.assertIsNone(old.states[2].update_field)
        unchanged, changes = self.proposals([new])
        self.assertEqual(unchanged, [new])
        self.assertFalse(changes)

    def test_does_not_guess_outcome_or_overwrite_another_terminal_update(self):
        old = self.legacy_route()
        old.states[-1].update_field = "custom_signed_by"
        with self.assertRaisesRegex(ValueError, "Rejected"):
            self.proposals([old])
        old.states[-1].update_field = None
        old.states[-1].state = old.transitions[-1].next_state = "Escalated"
        with self.assertRaisesRegex(ValueError, "Escalated"):
            self.proposals([old])

    def test_preserves_custom_acknowledgment_conditions(self):
        old = self.legacy_route()
        old.workflow_state_field = c.ACK_STATE
        _, changes = self.proposals([old])
        self.assertFalse(changes)

    def test_cutover_requires_boolean_before_accessing_database(self):
        from dinext_dms import route_cutover

        for value in (1, "true", "false", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                route_cutover.migrate_release_routes(value)

    def test_release_preview_compares_priority_and_acknowledgment(self):
        from dinext_dms import route_cutover

        priority = self.legacy_route()
        fallback = self.legacy_route()
        fallback.name = "Fallback"
        fallback.custom_selection_order = 20
        fallback.custom_activation_condition = "doc.review_requested == 1"
        ack = FakeRoute(
            name=DEFAULT_ACKNOWLEDGMENT + " (revision lifecycle)", workflow_state_field=c.ACK_STATE,
            custom_activation_condition="doc.docstatus == 1 and doc.workflow_state in ('Approved', 'Submitted') "
                                        "and doc.acknowledgment_state != 'Acknowledgment Completed'",
        )
        active = [priority, fallback, ack]
        proposed, changes = self.proposals(active)
        self.assertEqual(changes[ack.name].workflow_state_field, c.ACK_STATE)
        with (
            patch("frappe.get_all", side_effect=lambda doctype, **_: ["Manual", "Other"] if doctype == c.CATEGORY else []),
            patch("frappe.model.workflow.get_workflow_safe_globals", return_value={}),
        ):
            report = route_cutover._release_selection(active, proposed, changes)
            self.assertEqual({row["before"] for row in report["comparisons"]},
                             {priority.name, fallback.name, ack.name, None})
            with self.assertRaisesRegex(ValueError, "Workflow selection changed"):
                route_cutover._release_selection(active, [proposed[1], proposed[0], proposed[2]], changes)
        self.assertFalse(self.proposals(proposed)[1])
