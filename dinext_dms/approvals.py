"""Domain checks for the existing Dinext parallel approval engine."""

from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.model.workflow import has_approval_access, is_transition_condition_satisfied
from frappe.utils import get_url, get_url_to_form, now_datetime

from dinext_dms import constants as c
from dinext_dms.access import (
    document_allowed, permission_user, require_document, require_revision, revision_allowed, roles,
)
from dinext_dms.ingestion import validated_operation
from dinext_dms.revisions import (
    allow_revision_write,
    assert_working,
    lock_revision,
    require_workflow_editor,
    verify_snapshot,
)


def lock_dependencies(doctype, name):
    if doctype == c.REVISION:
        parent = frappe.db.get_value(c.REVISION, name, "document")
        if parent:
            return [(c.DOCUMENT, parent)]
    return []


def _condition_for_user(transition, revision, user):
    with permission_user(user):
        try:
            return is_transition_condition_satisfied(transition, revision)
        except Exception as exc:
            frappe.throw(_("Cannot evaluate the approval condition for action {0}: {1}").format(transition.action, exc))


def _matches_transition(transition, revision, user):
    return (
        transition.allowed in roles(user)
        and has_approval_access(user, revision, transition)
        and _condition_for_user(transition, revision, user)
    )


def active_candidate(revision, user):
    from dinext_common.workflow_approval.scenarios.service import get_context

    route = get_context(revision).get("workflow")
    if not route:
        return False
    return any(
        transition.state == revision.workflow_state and _matches_transition(transition, revision, user)
        for transition in frappe.get_cached_doc("Workflow", route).transitions
    )


class ApprovalRouteChanged(frappe.ValidationError):
    pass


def draft_lifecycle_actions(parent, record):
    actions = {"can_submit": False, "can_request_review": False, "review_workflow": None}
    if record.docstatus or record.workflow_state != c.DRAFT or record.sealed_at or record.review_requested:
        return actions
    can_start = (
        frappe.session.user in (record.owner, "Administrator")
        and document_allowed(parent, frappe.session.user, "edit")
    )
    try:
        route = approval_route(parent, record, validate=can_start)
    except frappe.ValidationError as exc:
        frappe.clear_last_message()
        actions["routing_error"] = str(exc)
        return actions
    if route:
        actions["review_workflow"] = route.name
        actions["can_request_review"] = can_start
        if can_start:
            actions["review_transition"] = {"action": c.REQUEST_REVIEW, "next_state": c.PENDING}
    else:
        # An importer can pass the object just inserted with ignore_permissions.
        # Evaluate actual session rights independently of those transient flags.
        actions["can_submit"] = all(
            frappe.has_permission(c.REVISION, right, doc=record, ignore_share_permissions=True)
            for right in ("write", "submit")
        )
    return actions


def approval_route(parent, record, *, review_key=None, sealed_at=None, validate=True):
    from dinext_common.workflow_approval.lifecycle import is_engine_enabled
    from dinext_common.workflow_approval.scenarios import service

    if not service.is_ready():
        frappe.throw(_("Dinext approvals are unavailable on this site."))
    probe = frappe.get_doc(record.as_dict())
    probe.review_requested = 1
    probe.sealed_at = sealed_at or now_datetime()
    # Operation IDs are assigned on start. Probe their populated shape on a read as well.
    probe.review_key = review_key or validated_operation("review", "route-preview")
    route = service.select_workflow(probe)
    if route:
        if not is_engine_enabled():
            frappe.throw(_("Dinext approvals are unavailable on this site."))
        if validate:
            _require_route(probe, parent, route)
    return route


def request_review(revision, request_id, expected_workflow=None):
    from dinext_common.workflow_approval import api

    parent, record = lock_revision(revision)
    require_workflow_editor(parent, record)
    require_revision(record, parent=parent)
    key = validated_operation("review", request_id)
    if record.review_key == key:
        return record
    assert_working(parent, record)
    if record.docstatus or record.workflow_state != c.DRAFT or record.sealed_at or record.review_requested:
        frappe.throw(_("Only a working draft can be sent for review."))
    sealed_at = now_datetime()
    route = approval_route(parent, record, review_key=key, sealed_at=sealed_at)
    if not route or (expected_workflow is not None and expected_workflow != route.name):
        frappe.throw(_("The approval route has changed. Reload the document before continuing."), ApprovalRouteChanged)
    verify_snapshot(parent, record)
    record.review_requested = 1
    record.sealed_at = sealed_at
    record.review_key = key
    with allow_revision_write():
        record.save(ignore_permissions=True)
    result = api.apply_workflow(
        {"doctype": c.REVISION, "name": record.name},
        c.REQUEST_REVIEW,
        request_id=key,
        workflow=route.name,
    )
    if not result.get("transitioned"):
        frappe.throw(_("Dinext did not start the review. Check the configured approval route."))
    return frappe.get_doc(c.REVISION, record.name)


def _require_route(record, parent, route):
    from dinext_common.workflow_approval.scenarios.service import select_workflow

    if not route or route.workflow_state_field != "workflow_state":
        frappe.throw(_("Configure a Dinext approval route for this document category."))
    states = {state.state for state in route.states}
    if (
        not route.states
        or route.states[0].state != c.DRAFT
        or c.APPROVED not in states
        or any(int(row.doc_status or 0) != int(row.state == c.APPROVED) for row in route.states)
    ):
        frappe.throw(_("The approval route must start in Draft and submit the revision in Approved."))
    start = [
        row
        for row in route.transitions
        if row.state == c.DRAFT
        and row.action == c.REQUEST_REVIEW
        and row.next_state == c.PENDING
        and (row.custom_parallel_approval_policy or "Any") == "Any"
        and _matches_transition(row, record, frappe.session.user)
    ]
    if len(start) != 1:
        frappe.throw(_("Configure one Request Document Review action for the revision author."))
    for row in route.transitions:
        if row.state in c.TERMINAL or row.next_state in {c.REGISTERED, c.SUBMITTED}:
            frappe.throw(_("A final revision cannot be reopened by its approval route."))
        if row.state != c.DRAFT:
            expected_role = c.EDITOR if row.next_state == c.WITHDRAWN else c.APPROVER
            if row.allowed != expected_role:
                frappe.throw(_("The approval route must use the Dinext document roles."))
    paths = {c.PENDING}
    while c.APPROVED not in paths:
        following = {row.next_state for row in route.transitions if row.state in paths}
        if not following.difference(paths):
            frappe.throw(_("The approval route must reach Approved."))
        paths.update(following)
    probe = frappe.get_doc(record.as_dict())
    probe.review_requested = 0
    for state in c.TERMINAL | {c.DRAFT}:
        probe.workflow_state = state
        if select_workflow(probe):
            frappe.throw(_("Revision routes must require the Review Requested flag."))
    probe.review_requested = 1
    probe.workflow_state = c.PENDING
    _check_cohort(probe, parent, route)


def _check_cohort(probe, parent, route):
    from frappe.utils.user import get_users_with_role

    possible = [
        row
        for row in route.transitions
        if row.state == probe.workflow_state and row.next_state not in {c.DRAFT, c.REJECTED, c.WITHDRAWN}
    ]
    for transition in possible:
        users = set(get_users_with_role(transition.allowed))
        eligible = {
            user
            for user in users
            if document_allowed(parent, user, "approve") and _matches_transition(transition, probe, user)
        }
        if transition.custom_parallel_approval_policy == "Minimum":
            minimum = max(1, int(transition.custom_minimum_approvals or 1))
        else:
            minimum = 1
        if len(eligible) >= minimum:
            return
    frappe.throw(_("The document category has too few eligible approvers."))


def validate_vote(source, next_state):
    parent = frappe.get_doc(c.DOCUMENT, source.document, for_update=True)
    if source.docstatus == 1:
        validate_acknowledgment(source, parent, next_state)
        return
    assert_working(parent, source)
    if not source.review_requested or not source.sealed_at:
        frappe.throw(_("This revision is not awaiting an approval decision."))
    if source.workflow_state == c.DRAFT:
        require_workflow_editor(parent, source)
    elif next_state == c.WITHDRAWN:
        require_document(parent, "edit")
    elif not document_allowed(parent, frappe.session.user, "approve"):
        frappe.throw(_("You do not have access to approve this revision."), frappe.PermissionError)
    if next_state in {c.REGISTERED, c.SUBMITTED, c.DRAFT}:
        frappe.throw(_("Create a new revision after returning this document for rework."))
    if next_state not in c.TERMINAL and source.workflow_state != c.DRAFT:
        from dinext_common.workflow_approval.scenarios.service import get_context

        route_name = get_context(source).get("workflow")
        if not route_name:
            frappe.throw(_("Configure a Dinext approval route for this document category."))
        probe = frappe.get_doc(source.as_dict())
        probe.workflow_state = next_state
        _check_cohort(probe, parent, frappe.get_doc("Workflow", route_name))
    verify_snapshot(parent, source)


def validate_acknowledgment(source, parent, next_state):
    from dinext_common.workflow_approval.scenarios.service import get_context
    from frappe.utils.user import get_users_with_role

    user = frappe.session.user
    context = get_context(source)
    if (
        source.workflow_state not in {c.SUBMITTED, c.APPROVED}
        or context["state_field"] != c.ACK_STATE
        or not revision_allowed(source, user, parent=parent)
    ):
        frappe.throw(_("This revision is not available for acknowledgment."), frappe.PermissionError)
    if source.get(c.ACK_STATE) == c.ACK_READY and next_state == c.ACK_PENDING:
        if not document_allowed(parent, user, "edit"):
            frappe.throw(_("Only a document editor can start acknowledgment."), frappe.PermissionError)
        route = frappe.get_doc("Workflow", context["workflow"])
        candidates = (
            row for row in route.transitions
            if row.state == c.ACK_PENDING and row.next_state == c.ACK_COMPLETED and row.allowed == c.ACKNOWLEDGER
        )
        probe = frappe.get_doc(source.as_dict())
        probe.set(c.ACK_STATE, c.ACK_PENDING)
        if not any(
            revision_allowed(probe, recipient, parent=parent) and _matches_transition(row, probe, recipient)
            for row in candidates for recipient in get_users_with_role(c.ACKNOWLEDGER)
        ):
            frappe.throw(_("No assigned users can acknowledge this revision."))
        return
    if (
        source.get(c.ACK_STATE) == c.ACK_PENDING
        and next_state == c.ACK_COMPLETED
        and c.ACKNOWLEDGER in roles(user)
    ):
        return
    frappe.throw(_("This acknowledgment action is not available."), frappe.PermissionError)


def email_context(task, source):
    if source.doctype != c.REVISION:
        return {}
    return {
        "document_link": get_url_to_form(c.REVISION, source.name),
        "revision_number": source.revision_number,
    }


def acknowledgment_email_permission(task, source, recipient):
    if source.doctype != c.REVISION or task.workflow_state != c.ACK_PENDING:
        return None
    return (
        task.approver == recipient
        and task.status == "Working"
        and task.round_status == "Open"
        and source.get(c.ACK_STATE) == c.ACK_PENDING
        and c.ACKNOWLEDGER in roles(recipient)
        and revision_allowed(source, recipient)
    )


def acknowledgment_digest_item(task, source, recipient):
    if not acknowledgment_email_permission(task, source, recipient):
        return {}
    query = urlencode({"document": source.document, "revision": source.name})
    return {
        "title": source.title,
        "document_number": source.document_number or "",
        "revision_number": source.revision_number,
        "link": get_url(f"/app/document-management-console?{query}"),
    }


def retain_history(doc, method=None):
    if doc.reference_doctype == c.REVISION and frappe.db.get_value(
        c.REVISION, doc.reference_name, "sealed_at"
    ):
        frappe.throw(_("Keep approval decisions with the sealed revision."), frappe.PermissionError)
