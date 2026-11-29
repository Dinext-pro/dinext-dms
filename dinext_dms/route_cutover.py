"""One-time bench command for migrating existing revision Workflow definitions."""

import ast
from collections import Counter

import frappe

from dinext_common.workflow_approval.scenarios import metadata, service
from dinext_common.workflow_approval.scenarios.workflow import DinextWorkflow
from dinext_dms import constants as c
from dinext_dms.workflow_setup import DEFAULT_ACKNOWLEDGMENT

CONDITION = metadata.CONDITION_FIELD
ORDER = metadata.ORDER_FIELD
MODES = ("Archive", "Controlled")
MODE_FIELDS = {"management_mode", "custom_management_mode", "custom_dinext_mode"}


def _field(node, name):
    return (
        isinstance(node, ast.Attribute) and node.attr == name
        and isinstance(node.value, ast.Name) and node.value.id == "doc"
    )


def _literal(node, choices):
    return isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in choices


def _check_dependencies(tree):
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and node.attr in MODE_FIELDS) or _literal(node, MODE_FIELDS):
            raise ValueError("Unrecognized management-mode dependency: " + ast.unparse(node))
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == "doc":
            if not isinstance(node.slice, ast.Constant):
                raise ValueError("Cannot verify dynamic document field access")
        if isinstance(node, ast.Call) and _field(node.func, "get"):
            if not node.args or not isinstance(node.args[0], ast.Constant):
                raise ValueError("Cannot verify dynamic document field access")


def _condition(source, categories, *, acknowledgment=False):
    metadata.validate_condition(source)
    if not source.strip():
        return source
    tree = ast.parse(source.strip(), mode="eval")
    changed = False

    class Rewrite(ast.NodeTransformer):
        def visit_Compare(self, node):
            nonlocal changed
            if len(node.ops) == 1 and isinstance(node.ops[0], ast.Eq):
                left, right = node.left, node.comparators[0]
                for field, literal in ((left, right), (right, left)):
                    if _field(field, "management_mode") and _literal(literal, MODES):
                        names = sorted(name for name, mode in categories.items() if mode == literal.value)
                        changed = True
                        return ast.parse("doc.category in " + repr(tuple(names)), mode="eval").body
                    if acknowledgment and _field(field, "workflow_state") and _literal(literal, {c.APPROVED}):
                        changed = True
                        return ast.parse("doc.workflow_state in ('Approved', 'Submitted')", mode="eval").body
            return self.generic_visit(node)

    tree = Rewrite().visit(tree)
    _check_dependencies(tree)
    result = ast.unparse(tree) if changed else source
    metadata.validate_condition(result)
    return result


def _proposals(active, categories):
    proposed = []
    changes = {}
    for original in active:
        try:
            for transition in original.transitions:
                if transition.condition:
                    _check_dependencies(ast.parse(transition.condition.strip(), mode="eval"))
                    metadata.validate_condition(transition.condition)
            for state in original.states:
                if state.get("update_field") in MODE_FIELDS:
                    raise ValueError("State updates a management-mode field")
            before = original.get(CONDITION) or ""
            after = _condition(before, categories, acknowledgment=original.name == DEFAULT_ACKNOWLEDGMENT)
        except (ValueError, SyntaxError) as exc:
            raise ValueError(f"{original.name}: {exc}") from exc
        if after == before:
            proposed.append(original)
            continue
        name = original.name + " (revision lifecycle)"
        if len(name) > 140 or frappe.db.exists("Workflow", name):
            raise ValueError(f"Successor Workflow name unavailable: {name}")
        copy = frappe.copy_doc(original)
        copy.name = copy.workflow_name = name
        copy.set(CONDITION, after)
        changes[original.name] = copy
        proposed.append(copy)
    return proposed, changes


def _check_selection(active, proposed, changes, categories):
    # The Common selector uses the same ordered first-match evaluator. Check each
    # condition individually too, so a higher-priority match cannot hide errors.
    successors = {name: route.name for name, route in changes.items()}
    coverage = Counter()

    def select(doc, routes):
        for route in routes:
            service._match_workflow(doc, [route])
        chosen = service._match_workflow(doc, routes)
        return chosen.name if chosen else None

    def compare(probe, future, label, *, draft=False):
        old = select(probe, active)
        new = select(future, proposed)
        if successors.get(old, old) != new:
            raise ValueError(f"Workflow selection changed for {label}: {old!r} -> {new!r}")
        if draft:
            selected = next((route for route in proposed if route.name == new), None)
            if probe.management_mode == "Archive" and new:
                raise ValueError(f"Previously direct submission would start {new} for {label}")
            if probe.management_mode == "Controlled" and (
                not selected or selected.workflow_state_field != "workflow_state"
                or not any(s.state == c.APPROVED and int(s.doc_status or 0) == 1 for s in selected.states)
            ):
                raise ValueError(f"No submitting approval Workflow for {label}")
        coverage[(old, new)] += 1
        return old

    def inspect(base, mode, label):
        draft = frappe._dict(base, doctype=c.REVISION, workflow_state=c.DRAFT, docstatus=0,
                             review_requested=1, management_mode=mode)
        future = frappe._dict(draft, management_mode=None)
        compare(draft, future, label, draft=True)
        for status in (0, 1):
            probe = frappe._dict(draft, review_requested=0, docstatus=status,
                                 workflow_state=c.APPROVED if status else c.DRAFT)
            future = frappe._dict(probe, management_mode=None)
            old = compare(probe, future, label)
            if status and old == DEFAULT_ACKNOWLEDGMENT:
                future.workflow_state = c.SUBMITTED
                direct = select(future, proposed)
                if direct != successors.get(old, old):
                    raise ValueError(f"Direct submission selects a different acknowledgment Workflow for {label}")

    for category, mode in categories.items():
        inspect({"category": category, c.ACK_STATE: c.ACK_READY}, mode, category)
    cards = frappe.get_all(c.DOCUMENT, filters={c.OWNER_FIELD: c.PROVIDER},
                           fields=["name", "title", "owner", "category", c.MANAGEMENT_MODE, c.COMPANY,
                                   c.TARGET_DOCTYPE, c.TARGET_NAME, c.TARGET_CREATION])
    for card in cards:
        mode = card.get(c.MANAGEMENT_MODE) or categories.get(card.category)
        if mode not in MODES:
            raise ValueError(f"Unknown routing scope for Document {card.name}")
        inspect({"document": card.name, "category": card.category, "title": card.title, "owner": card.owner,
                 "company": card.get(c.COMPANY), "primary_doctype": card.get(c.TARGET_DOCTYPE),
                 "primary_name": card.get(c.TARGET_NAME), "primary_creation": card.get(c.TARGET_CREATION),
                 c.ACK_STATE: c.ACK_READY}, mode, card.name)
    revisions = frappe.get_all(c.REVISION, pluck="name")
    for name in revisions:
        row = frappe.get_doc(c.REVISION, name).as_dict()
        compare(row, row, name)
        mode = row.get("management_mode") or categories.get(row.category)
        if mode not in MODES:
            raise ValueError(f"Unknown historical routing scope for {name}")
        inspect(row, mode, name)
    return {
        "categories": dict(Counter(categories.values())), "documents": len(cards), "revisions": len(revisions),
        "comparisons": [{"before": before, "after": after, "count": count}
                        for (before, after), count in coverage.items()],
    }


def run(apply=False):
    """Preview or apply in one transaction. Stop site writers during application."""
    if type(apply) is not bool:
        raise ValueError("apply must be a JSON boolean")
    frappe.only_for("System Manager")
    if not service.is_ready() or not isinstance(frappe.new_doc("Workflow"), DinextWorkflow):
        raise ValueError("Dinext Workflow scenarios must be installed and enabled")
    categories = dict(frappe.get_all(c.CATEGORY, fields=["name", c.CATEGORY_MODE], as_list=True))
    active = service._definitions(c.REVISION)
    proposed, changes = _proposals(active, categories)
    report = {"applied": False, "changes": [
        {"original": name, "successor": route.name, "selection_order": route.get(ORDER),
         "activation_condition": route.get(CONDITION)} for name, route in changes.items()
    ]}
    if not changes:
        return report
    for name, mode in categories.items():
        if mode not in MODES:
            raise ValueError(f"Unknown legacy mode for category {name}: {mode!r}")
    report.update(_check_selection(active, proposed, changes, categories))
    if apply:
        frappe.db.savepoint("revision_route_cutover")
        try:
            orders = frappe.get_all("Workflow", filters={"document_type": c.REVISION}, pluck=ORDER)
            parked = max(int(order or 0) for order in orders)
            for name, route in changes.items():
                # The unique order constraint includes inactive definitions.
                parked += 1
                frappe.db.set_value("Workflow", name, {"is_active": 0, ORDER: parked}, update_modified=False)
                frappe.clear_document_cache("Workflow", name)
                route.insert()
            actual = service._definitions(c.REVISION)
            if [r.name for r in actual] != [r.name for r in proposed]:
                raise ValueError("Installed Workflow order differs from the preview")
        except Exception:
            frappe.db.rollback(save_point="revision_route_cutover")
            raise
        report["applied"] = True
    return report
