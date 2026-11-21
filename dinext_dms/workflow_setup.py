"""Create an example route using standard Dinext Workflow records."""

import frappe
from frappe import _

from dinext_dms import constants as c


def create_controlled_workflow(name="Dinext Document Review", category=None, minimum=0, *, selection_order=10):
    frappe.only_for("System Manager")
    if frappe.db.exists("Workflow", name):
        return name

    states = (c.DRAFT, c.PENDING, c.APPROVED, c.REJECTED, c.WITHDRAWN)
    actions = (c.REQUEST_REVIEW, c.APPROVE_ACTION, c.REJECT_ACTION, c.WITHDRAW_ACTION)
    for state in states:
        if not frappe.db.exists("Workflow State", state):
            frappe.get_doc({"doctype": "Workflow State", "workflow_state_name": state}).insert()
    for action in actions:
        if not frappe.db.exists("Workflow Action Master", action):
            frappe.get_doc({"doctype": "Workflow Action Master", "workflow_action_name": action}).insert()

    condition = "doc.review_requested == 1 and doc.management_mode == 'Controlled'"
    if category:
        if not frappe.db.exists(c.CATEGORY, category):
            frappe.throw(_("Create the document category first."))
        condition += " and doc.category == " + repr(category)
    author = "doc.owner == frappe.session.user"
    route = frappe.get_doc(
        {
            "doctype": "Workflow",
            "workflow_name": name,
            "document_type": c.REVISION,
            "is_active": 1,
            "workflow_state_field": "workflow_state",
            "custom_activation_condition": condition,
            "custom_selection_order": selection_order,
            "states": [
                {
                    "state": state,
                    "doc_status": "0",
                    "allow_edit": c.EDITOR if state == c.DRAFT else c.APPROVER,
                }
                for state in states
            ],
            "transitions": [
                _action(
                    c.DRAFT, c.REQUEST_REVIEW, c.PENDING, c.EDITOR, condition=author, allow_self_approval=1
                ),
                _action(
                    c.PENDING,
                    c.APPROVE_ACTION,
                    c.APPROVED,
                    c.APPROVER,
                    custom_parallel_approval_policy="Minimum" if minimum else "All",
                    custom_minimum_approvals=minimum or 1,
                ),
                _action(c.PENDING, c.REJECT_ACTION, c.REJECTED, c.APPROVER, custom_comment_is_required=1),
                _action(
                    c.PENDING,
                    c.WITHDRAW_ACTION,
                    c.WITHDRAWN,
                    c.EDITOR,
                    condition=author,
                    allow_self_approval=1,
                ),
            ],
        }
    )
    route.insert()
    return route.name


def _action(state, action, next_state, allowed, **fields):
    return {
        "state": state,
        "action": action,
        "next_state": next_state,
        "allowed": allowed,
        "custom_parallel_approval_policy": "Any",
        **fields,
    }
