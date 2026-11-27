"""Install defaults using standard Dinext Workflow records."""

import frappe
from frappe import _

from dinext_dms import constants as c

DEFAULT_APPROVAL = "Dinext Document Revision Approval"
DEFAULT_ACKNOWLEDGMENT = "Dinext Document Revision Acknowledgment"


def _is_legacy_approval(route):
    return route.workflow_state_field == "workflow_state" and any(
        row.state == c.APPROVED and int(row.doc_status or 0) == 0 for row in route.states
    )


def configure_approval_route():
    for workflow in frappe.get_all("Workflow", filters={"document_type": c.REVISION, "is_active": 1}):
        route = frappe.get_doc("Workflow", workflow.name)
        if _is_legacy_approval(route):
            # Running processes and adopted legacy tasks resolve their Workflow by name.
            # Do not revise the definition timestamp: votes refer to that definition.
            frappe.db.set_value("Workflow", route.name, "is_active", 0, update_modified=False)
            frappe.clear_document_cache("Workflow", route.name)
    name = DEFAULT_APPROVAL
    if frappe.db.exists("Workflow", name) and _is_legacy_approval(frappe.get_doc("Workflow", name)):
        name += " with Submit"
    create_controlled_workflow(name, selection_order=next_selection_order())


def next_selection_order():
    orders = frappe.get_all(
        "Workflow", filters={"document_type": c.REVISION}, pluck="custom_selection_order"
    )
    return max([0, *(int(value or 0) for value in orders)]) + 10


def create_controlled_workflow(name="Dinext Document Review", category=None, minimum=0, *, selection_order=10):
    frappe.only_for("System Manager")
    if frappe.db.exists("Workflow", name):
        return name

    states = (c.DRAFT, c.PENDING, c.APPROVED, c.REJECTED, c.WITHDRAWN)
    actions = (c.REQUEST_REVIEW, c.APPROVE_ACTION, c.REJECT_ACTION, c.WITHDRAW_ACTION)
    _ensure_workflow_records(states, actions)

    condition = "doc.docstatus == 0 and doc.review_requested == 1 and doc.management_mode == 'Controlled'"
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
                    "doc_status": "1" if state == c.APPROVED else "0",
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


def configure_acknowledgment_route():
    if not frappe.db.exists("Email Template", c.ACK_DIGEST):
        frappe.get_doc(
            {
                "doctype": "Email Template",
                "name": c.ACK_DIGEST,
                "subject": "{{ _('Documents for Acknowledgment') }}",
                "use_html": 1,
                "response_html": (
                    "<ul>{% for row in rows %}<li><a href=\"{{ row.link | e }}\">"
                    "{{ row.document_number | e }} — {{ row.title | e }} "
                    "({{ _('Revision') }} {{ row.revision_number | e }})"
                    "</a></li>{% endfor %}</ul>"
                ),
            }
        ).insert()
    if frappe.db.exists("Workflow", DEFAULT_ACKNOWLEDGMENT):
        return

    states = (c.ACK_READY, c.ACK_PENDING, c.ACK_COMPLETED)
    _ensure_workflow_records(states, (c.ACK_START, c.ACK_CONFIRM))
    frappe.get_doc(
        {
            "doctype": "Workflow",
            "workflow_name": DEFAULT_ACKNOWLEDGMENT,
            "document_type": c.REVISION,
            "is_active": 1,
            "workflow_state_field": c.ACK_STATE,
            "custom_activation_condition": (
                "doc.docstatus == 1 and doc.workflow_state == 'Approved' "
                f"and doc.{c.ACK_STATE} != {c.ACK_COMPLETED!r}"
            ),
            "custom_selection_order": next_selection_order(),
            "send_email_alert": 1,
            "custom_group_workflow_action_emails": 1,
            "custom_group_interval_unit": "Days",
            "custom_group_interval_value": 1,
            "custom_group_send_times": "09:00",
            "custom_group_email_template": c.ACK_DIGEST,
            "states": [
                {
                    "state": state,
                    "doc_status": "1",
                    "send_email": int(state == c.ACK_PENDING),
                    "allow_edit": c.EDITOR if state == c.ACK_READY else c.ACKNOWLEDGER,
                }
                for state in states
            ],
            "transitions": [
                _action(c.ACK_READY, c.ACK_START, c.ACK_PENDING, c.EDITOR, allow_self_approval=1),
                _action(
                    c.ACK_PENDING, c.ACK_CONFIRM, c.ACK_COMPLETED, c.ACKNOWLEDGER,
                    allow_self_approval=1, send_email_to_creator=1, custom_parallel_approval_policy="All",
                ),
            ],
        }
    ).insert()


def _ensure_workflow_records(states, actions):
    styles = {c.ACK_PENDING: "Info", c.ACK_COMPLETED: "Success"}
    icons = {c.ACK_START: "arrow-right", c.ACK_CONFIRM: "check", c.APPROVE_ACTION: "check", c.REJECT_ACTION: "close"}
    for doctype, field, names in (
        ("Workflow State", "workflow_state_name", states),
        ("Workflow Action Master", "workflow_action_name", actions),
    ):
        for name in names:
            if not frappe.db.exists(doctype, name):
                record = {"doctype": doctype, field: name}
                if doctype == "Workflow State" and name in styles:
                    record["style"] = styles[name]
                if doctype == "Workflow Action Master" and name in icons:
                    record["custom_icon"] = icons[name]
                frappe.get_doc(record).insert()


def _action(state, action, next_state, allowed, **fields):
    return {
        "state": state,
        "action": action,
        "next_state": next_state,
        "allowed": allowed,
        "custom_parallel_approval_policy": "Any",
        **fields,
    }
