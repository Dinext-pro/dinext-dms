"""Install defaults using standard Dinext Workflow records."""

import frappe
from frappe import _

from dinext_dms import constants as c

DEFAULT_APPROVAL = "Dinext Document Revision Approval"
ASSIGNED_APPROVAL = "Dinext Document Revision Assigned Approvers"
DEFAULT_ACKNOWLEDGMENT = "Dinext Document Revision Acknowledgment"
INDEPENDENT_ACKNOWLEDGMENT = "Dinext Document Acknowledgment Workflow"


def configure_approval_route():
    # The standard Workflow form also looks up states of revisions submitted outside Workflow.
    _ensure_workflow_records([c.REGISTERED, c.SUBMITTED], [])
    _configure_assigned_approval_route()
    create_approval_workflow(DEFAULT_APPROVAL, selection_order=next_selection_order())


def _configure_assigned_approval_route():
    if frappe.db.exists("Workflow", ASSIGNED_APPROVAL):
        return

    routes_by_order = dict(
        frappe.db.get_values(
            "Workflow",
            {"document_type": c.REVISION},
            ["custom_selection_order", "name"],
            for_update=True,
        )
    )
    if ASSIGNED_APPROVAL in routes_by_order.values():
        return

    first_free_order = 1
    while first_free_order in routes_by_order:
        first_free_order += 1

    # Move from the free slot backwards to respect Common's unique order constraint.
    moved = {}
    for order in range(first_free_order - 1, 0, -1):
        name = routes_by_order[order]
        # Selection order is independent of the Workflow definition pinned by running processes.
        frappe.db.set_value("Workflow", name, "custom_selection_order", order + 1, update_modified=False)
        moved[name] = order + 1

    create_approval_workflow(ASSIGNED_APPROVAL, selection_order=1, assigned_approvers=True)
    if moved:
        frappe.logger("dinext_dms").info(
            "Reserved Workflow selection order 1 for %s. Shifted revision workflows to %s.",
            ASSIGNED_APPROVAL,
            moved,
        )


def next_selection_order(doctype=c.REVISION):
    orders = frappe.get_all(
        "Workflow", filters={"document_type": doctype}, pluck="custom_selection_order"
    )
    return max([0, *(int(value or 0) for value in orders)]) + 10


def create_approval_workflow(
    name="Dinext Document Review", category=None, minimum=0, *, selection_order=10, assigned_approvers=False
):
    frappe.only_for("System Manager")
    if frappe.db.exists("Workflow", name):
        return name

    states = (c.DRAFT, c.PENDING, c.APPROVED, c.REJECTED, c.WITHDRAWN)
    actions = (c.REQUEST_REVIEW, c.APPROVE_ACTION, c.REJECT_ACTION, c.WITHDRAW_ACTION)
    _ensure_workflow_records(states, actions)

    condition = "doc.docstatus == 0 and doc.review_requested == 1"
    if category:
        if not frappe.db.exists(c.CATEGORY, category):
            frappe.throw(_("Create the document category first."))
        condition += " and doc.category == " + repr(category)
    reviewer_role = c.APPROVER
    reviewer_fields = {}
    if assigned_approvers:
        condition += f" and doc.{c.APPROVAL_ASSIGNEES}"
        reviewer_role = "All"
        reviewer_fields["allow_self_approval"] = 0
        reviewer_fields["condition"] = (
            "frappe.session.user in [row.get('user') for row in "
            f"(doc.get('{c.APPROVAL_ASSIGNEES}') or [])]"
        )

    author = "doc.owner == frappe.session.user"
    route = frappe.get_doc(
        {
            "doctype": "Workflow",
            "workflow_name": name,
            "document_type": c.REVISION,
            "is_active": int(bool(category or assigned_approvers)),
            "workflow_state_field": "workflow_state",
            "custom_activation_condition": condition,
            "custom_selection_order": selection_order,
            "states": [
                {
                    "state": state,
                    "doc_status": "0",
                    **({"update_field": "approval_outcome", "update_value": state}
                       if state in {c.APPROVED, c.REJECTED, c.WITHDRAWN} else {}),
                    "allow_edit": c.EDITOR if state == c.DRAFT else c.APPROVER,
                    "is_optional_state": int(state in {c.DRAFT, c.REJECTED, c.WITHDRAWN}),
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
                    reviewer_role,
                    custom_parallel_approval_policy="Minimum" if minimum else "All",
                    custom_minimum_approvals=minimum or 1,
                    **reviewer_fields,
                ),
                _action(
                    c.PENDING, c.REJECT_ACTION, c.REJECTED, reviewer_role,
                    custom_comment_is_required=1, **reviewer_fields,
                ),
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


# Keep the established installer API for callers with category-specific routes.
create_controlled_workflow = create_approval_workflow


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
    if frappe.db.exists("Workflow", INDEPENDENT_ACKNOWLEDGMENT):
        return

    states = (c.ACK_READY, c.ACK_PENDING, c.ACK_COMPLETED)
    _ensure_workflow_records(states, (c.ACK_START, c.ACK_CONFIRM))
    frappe.get_doc(
        {
            "doctype": "Workflow",
            "workflow_name": INDEPENDENT_ACKNOWLEDGMENT,
            "document_type": c.REVISION,
            "is_active": 1,
            "workflow_state_field": c.ACK_STATE,
            "custom_activation_condition": (
                f"doc.{c.ACK_REQUESTED} == 1 and doc.docstatus == 1 and (doc.publication_status == {c.EFFECTIVE_STATUS!r} "
                f"or (not doc.publication_status and not doc.review_requested and not doc.approval_outcome "
                f"and doc.workflow_state in ({c.SUBMITTED!r}, {c.APPROVED!r}))) "
                f"and (not doc.{c.ACK_STATE} or doc.{c.ACK_STATE} == frappe.db.get_value("
                f"'Workflow Document State', {{'parent': {INDEPENDENT_ACKNOWLEDGMENT!r}, 'idx': 1}}, 'state'))"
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
                    "is_optional_state": int(state == c.ACK_READY),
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
    styles = {c.REGISTERED: "Success", c.SUBMITTED: "Success", c.ACK_PENDING: "Info", c.ACK_COMPLETED: "Success"}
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
