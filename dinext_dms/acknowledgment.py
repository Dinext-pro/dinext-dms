"""Run acknowledgment on its own Workflow source linked to the published revision."""

from contextvars import ContextVar
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.utils import get_url
from frappe.utils.user import get_users_with_role

from dinext_dms import constants as c
from dinext_dms.access import (
    document_allowed, require_document, require_no_protected_shares, require_revision, revision_allowed,
)
from dinext_dms.ingestion import validated_operation
from dinext_dms.revisions import is_published_revision, lock_revision, was_published

DOCTYPE = "Dinext Document Acknowledgment"
starting_revision = ContextVar("dinext_dms_starting_acknowledgment", default=None)


def _live_revision(source):
    try:
        revision = frappe.get_doc(c.REVISION, source.revision)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return None
    if revision.document == source.document and was_published(revision):
        return revision
    return None


def can_read(source, user):
    if not user or user == "Guest" or not frappe.db.get_value("User", user, "enabled"):
        return False
    revision = _live_revision(source)
    return bool(revision and revision_allowed(revision, user))


def has_permission(doc=None, ptype="read", user=None, **kwargs):
    if doc is None:
        return None
    require_no_protected_shares((DOCTYPE,))
    return ptype in {"read", "select", "report", "export", "print", "email"} and can_read(
        doc, user or frappe.session.user
    )


def permission_query(user=None, doctype=None):
    user = user or frappe.session.user
    if user == "Administrator":
        return ""
    require_no_protected_shares((DOCTYPE,))
    allowed = [
        name for name in frappe.get_all(DOCTYPE, pluck="name")
        if can_read(frappe.get_doc(DOCTYPE, name), user)
    ]
    if not allowed:
        return "1=0"
    return frappe.qb.DocType(DOCTYPE).name.isin(allowed).get_sql(with_namespace=True, quote_char="`")


def console_link(source):
    query = urlencode({"document": source.document, "revision": source.revision})
    return get_url(f"/app/document-management-console?{query}")


def email_dependencies(source):
    return [(c.REVISION, source.revision)] if source.doctype == DOCTYPE else []


def lock_dependencies(name):
    # Publication and trash take the Document lock before changing revisions.
    document = frappe.db.get_value(DOCTYPE, name, "document")
    return [(c.DOCUMENT, document)] if document else []


def workflow_matches(workflow):
    return workflow.document_type == DOCTYPE and workflow.workflow_state_field == c.ACK_STATE


def _can_start(parent, revision, user):
    return (
        revision.docstatus == 1
        and parent.get(c.EFFECTIVE) == revision.name
        and is_published_revision(revision)
        and document_allowed(parent, user, "edit")
        and revision_allowed(revision, user, parent=parent)
    )


def _legacy_acknowledgment_started(revision):
    state = revision.get(c.ACK_STATE)
    if not state:
        return False
    workflows = frappe.get_all(
        "Workflow", filters={"document_type": c.REVISION, "workflow_state_field": c.ACK_STATE}, pluck="name",
    )
    if workflows and frappe.db.exists("Workflow Process", {
        "reference_doctype": c.REVISION, "reference_name": revision.name,
        "workflow": ("in", workflows), "source_created_at": revision.creation,
        "started_at": ("is", "set"),
    }):
        return True
    # Processes predating scenario contexts still keep their acknowledgment state on the revision.
    initial_states = {c.ACK_READY}
    for name in workflows:
        route = frappe.get_cached_doc("Workflow", name)
        if route.states:
            initial_states.add(route.states[0].state)
    return state not in initial_states


def _new_source(parent, revision, operation_key=None):
    return frappe.get_doc({
        "doctype": DOCTYPE,
        "owner": frappe.session.user,
        "document": parent.name,
        "revision": revision.name,
        "title": revision.title,
        "document_number": revision.document_number,
        "revision_number": revision.revision_number,
        "category": revision.category,
        "operation_key": operation_key,
    })


def _can_receive_start_task(role, user):
    if role == "All":
        return bool(frappe.db.exists("User", {"name": user, "enabled": 1, "user_type": "System User"}))
    return user in get_users_with_role(role)


def _start_transitions(source):
    from dinext_common.workflow_approval.lifecycle import is_engine_enabled
    from dinext_common.workflow_approval.scenarios import service
    from dinext_dms.approvals import _start_actions

    if not is_engine_enabled() or not service.is_ready():
        frappe.throw(_("Dinext approvals are unavailable on this site."))
    workflow = service.select_workflow(source)
    if not workflow or not workflow_matches(workflow) or not workflow.states:
        frappe.throw(_("Configure a Workflow for document acknowledgment."))
    _validate_workflow(workflow)
    starts = _start_actions(workflow, source, state_field=c.ACK_STATE)
    available = [row for row in starts if _can_receive_start_task(row.allowed, frappe.session.user)]
    if starts and not available:
        frappe.throw(_("You cannot receive a task for the starting action of this acknowledgment Workflow."))
    return workflow, available


def _validate_workflow(workflow):
    if any(int(row.doc_status or 0) or row.get("update_field") for row in workflow.states):
        frappe.throw(_("Acknowledgment Workflow states must keep Doc Status 0 and leave record fields unchanged."))


def start_options(parent, revision):
    if not _can_start(parent, revision, frappe.session.user):
        return {}
    if frappe.db.exists(DOCTYPE, {"revision": revision.name}) or _legacy_acknowledgment_started(revision):
        return {}
    try:
        workflow, transitions = _start_transitions(_new_source(parent, revision))
    except frappe.ValidationError as exc:
        frappe.clear_last_message()
        return {"routing_error": str(exc)}
    return {
        "acknowledgment_workflow": workflow.name,
        "acknowledgment_transitions": [
            {"action": row.action, "next_state": row.next_state, "transition_uuid": row.custom_transition_uuid,
             "comment_is_required": bool(row.custom_comment_is_required)}
            for row in transitions
        ],
    }


@frappe.whitelist(methods=["POST"])
def start(
    revision: str, operation_id: str, expected_workflow: str | None = None,
    transition_uuid: str | None = None, comment: str | None = None,
) -> dict[str, str]:
    from dinext_common.workflow_approval import api
    from dinext_common.workflow_approval.engine import NoEligibleApproversError, _atomic_workflow_attempt
    from dinext_common.workflow_approval.scenarios.service import get_context
    from dinext_dms.approvals import ApprovalRouteChanged, _open_workflow_tasks

    parent, record = lock_revision(revision)
    require_document(parent, "edit")
    require_revision(record, parent=parent)
    key = validated_operation("acknowledgment", operation_id)
    existing = frappe.db.get_value(DOCTYPE, {"revision": revision}, ["name", "operation_key"], as_dict=True)
    if existing and existing.operation_key == key:
        return {"name": existing.name}
    if not _can_start(parent, record, frappe.session.user):
        frappe.throw(_("Only the effective submitted revision can be sent for acknowledgment."), frappe.PermissionError)
    if existing or _legacy_acknowledgment_started(record):
        frappe.throw(_("Acknowledgment has already started for this revision."), ApprovalRouteChanged)

    source = _new_source(parent, record, key)
    workflow, transitions = _start_transitions(source)
    if expected_workflow is not None and workflow.name != expected_workflow:
        frappe.throw(_("The acknowledgment route has changed. Reload the document before continuing."),
                     ApprovalRouteChanged)
    selected = [row for row in transitions if not transition_uuid or row.custom_transition_uuid == transition_uuid]
    if len(selected) != 1:
        frappe.throw(_("Select an available starting action for this acknowledgment route."), frappe.PermissionError)
    transition = selected[0]

    rollback_on = (NoEligibleApproversError, frappe.ValidationError, frappe.PermissionError)
    try:
        with _atomic_workflow_attempt(rollback_on=rollback_on):
            token = starting_revision.set(revision)
            try:
                source.insert(ignore_permissions=True)
            finally:
                starting_revision.reset(token)
            result = api.apply_workflow(
                {"doctype": DOCTYPE, "name": source.name}, transition.action, request_id=key,
                workflow=workflow.name, transition_uuid=transition.custom_transition_uuid, comment=comment,
            )
            source.reload()
            if not result["transitioned"] or not _open_workflow_tasks(source, get_context(source)):
                frappe.throw(_("No assigned users can acknowledge this revision."))
    except NoEligibleApproversError:
        frappe.throw(_("No assigned users can acknowledge this revision."))
    return {"name": source.name}


def assigned_actions(source, route, user, assigned):
    from dinext_dms.approvals import _matches_transition

    if not assigned or not can_read(source, user):
        return []
    state = source.get(c.ACK_STATE)
    if route.states and state == route.states[0].state:
        revision = _live_revision(source)
        parent = frappe.get_doc(c.DOCUMENT, source.document)
        if not revision or not _can_start(parent, revision, user):
            return []
    return [
        row for row in route.transitions
        if row.state == state and row.custom_transition_uuid in assigned and _matches_transition(row, source, user)
    ]


def validate_vote(source, next_state):
    from dinext_common.workflow_approval.engine import _current_transitions
    from dinext_common.workflow_approval.scenarios.service import is_terminal
    from dinext_dms.approvals import acknowledgment_actions

    actions = acknowledgment_actions(source, frappe.session.user, include_start=True)
    choice = next((row for row in actions if row.next_state == next_state), None)
    if not choice:
        frappe.throw(_("This acknowledgment action is not available."), frappe.PermissionError)
    workflow = frappe.get_cached_doc("Workflow", choice.parent)
    _validate_workflow(workflow)
    terminal = is_terminal(workflow, next_state)
    if terminal and choice.state != workflow.states[0].state:
        return
    probe = frappe.get_doc(source.as_dict())
    probe.set(c.ACK_STATE, next_state)
    cohorts = _current_transitions(probe, workflow, next_state) if not terminal else ()
    if not cohorts or any(not row["eligible_approvers"] for row in cohorts):
        frappe.throw(_("No assigned users can acknowledge this revision."))
