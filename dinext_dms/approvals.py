"""Domain checks for the existing Dinext parallel approval engine."""

from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.model.workflow import has_approval_access, is_transition_condition_satisfied
from frappe.utils import get_url, get_url_to_form, now_datetime

from dinext_dms import approver_selection, constants as c
from dinext_dms.access import (
    dms_submit_permissions, document_allowed, permission_user, require_document, require_primary_record_read,
    require_revision, revision_allowed, roles,
)
from dinext_dms.ingestion import validated_operation
from dinext_dms.revisions import (
    allow_revision_write,
    assert_working,
    lock_revision,
    require_workflow_editor,
    can_edit_current_fields,
    is_published_revision,
    is_unsealed_draft,
    verify_snapshot,
)


# Common checks source readability before creating each personal task.
# This scope exists only during preparation of that revision's own round.
_round_sources = ContextVar("dms_preparing_workflow_round", default=None)


@contextmanager
def preparing_round(source_name=None):
    sources = {source_name} if source_name else set()
    token = _round_sources.set(sources)
    try:
        yield sources
    finally:
        _round_sources.reset(token)


def building_round_for(name):
    sources = _round_sources.get()
    return sources is not None and name in sources


@contextmanager
def vote_context():
    """Let Common finish the process before attempting a same-transaction publication."""
    from dinext_dms.release import activate_revision

    with preparing_round() as sources:
        yield
        for name in sources:
            activate_revision(name)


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


class _ReviewWithoutApprovers(Exception):
    pass


def editable_requests(parent, record):
    if parent.get(c.WORKING) == record.name and is_unsealed_draft(record):
        return set(c.WORKFLOW_REQUEST_FIELDS)
    if record.docstatus != 1 or not can_edit_current_fields(parent, record):
        return set()
    if not record.get(c.ACK_STATE):
        return {c.ACK_REQUESTED}

    from dinext_common.workflow_approval.scenarios import service

    process = service.active_process(record)
    if process:
        allowed = process.status == "Prepared" and acknowledgment_workflow(
            frappe.get_cached_doc("Workflow", process.workflow)
        )
    else:
        previous = frappe.db.get_value(service.CONTEXT, service.source_key(record), "last_process")
        # Clearing a prepared request leaves the initial state on the revision.
        allowed = previous and frappe.db.get_value(service.PROCESS, previous, ["status", "started_at"]) == (
            "Cancelled", None,
        )
    return {c.ACK_REQUESTED} if allowed else set()


def draft_lifecycle_actions(parent, record):
    actions = {"can_submit": False, "can_request_review": False, "review_workflow": None}
    if parent.get(c.WORKING) != record.name or not is_unsealed_draft(record):
        return actions
    can_start = document_allowed(parent, frappe.session.user, "edit", revision=record)
    try:
        route = approval_route(parent, record, validate=can_start)
        if route:
            actions["review_workflow"] = route.name
            if can_start and record.review_requested:
                starts = _start_actions(route, record)
                actions["review_transitions"] = [
                    {"action": row.action, "next_state": row.next_state, "transition_uuid": row.custom_transition_uuid,
                     "comment_is_required": bool(row.custom_comment_is_required)}
                    for row in starts
                ]
                actions["can_request_review"] = bool(starts)
                if starts:
                    actions["review_transition"] = actions["review_transitions"][0]
        else:
            with dms_submit_permissions(record):
                actions["can_submit"] = all(
                    frappe.has_permission(c.REVISION, right, doc=record, ignore_share_permissions=True)
                    for right in ("write", "submit")
                )
    except frappe.ValidationError as exc:
        frappe.clear_last_message()
        actions["routing_error"] = str(exc)
    return actions


def approval_route(parent, record, *, validate=True):
    from dinext_common.workflow_approval.lifecycle import is_engine_enabled
    from dinext_common.workflow_approval.scenarios import service

    if not service.is_ready():
        frappe.throw(_("Dinext approvals are unavailable on this site."))
    source = record
    if record.get(c.APPROVAL_ASSIGNEES) and not approver_selection.enabled(record.category):
        source = frappe.get_doc(record.as_dict())
        source.set(c.APPROVAL_ASSIGNEES, [])
    route = service.select_workflow(source)
    if route:
        if not is_engine_enabled():
            frappe.throw(_("Dinext approvals are unavailable on this site."))
        if validate:
            _require_route(source, parent, route)
    return route


def outcome_workflow(route):
    return bool(route and any(row.get("update_field") == "approval_outcome" for row in route.states))


def state_outcome(route, state):
    return next((row.update_value for row in route.states
                 if row.state == state and row.get("update_field") == "approval_outcome"), None)


def is_outcome_review(record):
    if not record or not record.review_requested or not record.sealed_at:
        return False
    if record.get("publication_status") == c.RELEASE_IN_REVIEW:
        return True
    from dinext_common.workflow_approval.scenarios.service import get_context

    name = get_context(record).get("workflow")
    return bool(name and outcome_workflow(frappe.get_cached_doc("Workflow", name)))


def validate_outcome_route(route):
    if not route or route.workflow_state_field != "workflow_state" or not route.states:
        frappe.throw(_("Configure a Dinext approval route for this document category."))
    destinations = {}
    for transition in route.transitions:
        destinations.setdefault(transition.state, set()).add(transition.next_state)
    reachable = set()
    pending = [route.states[0].state]
    while pending:
        state = pending.pop()
        if state not in reachable:
            reachable.add(state)
            pending.extend(destinations.get(state, ()))
    positive = False
    for row in route.states:
        if row.state not in reachable:
            frappe.throw(_("Workflow state {0} is unreachable.").format(row.state))
        if int(row.doc_status or 0):
            frappe.throw(_("Set Doc Status to 0 for approval state {0}. DMS submits the revision on its effective date.").format(row.state))
        terminal = row.state not in destinations
        setting = row.get("update_field") == "approval_outcome"
        if terminal and (not setting or row.update_value not in (c.APPROVED, c.REJECTED, c.WITHDRAWN)):
            frappe.throw(_("Set a valid approval outcome for final state {0}.").format(row.state))
        if not terminal and setting:
            frappe.throw(_("Approval outcome can only be set at a final state. Check {0}.").format(row.state))
        positive |= bool(terminal and row.update_value == c.APPROVED)
    if not positive or not route.transitions:
        frappe.throw(_("Workflow {0} needs a reachable final state with the Approved outcome.").format(route.name))


def _start_actions(route, probe, *, state_field="workflow_state"):
    state = route.states[0].state
    probe.set(state_field, state)
    return [row for row in route.transitions if row.state == state
            and _matches_transition(row, probe, frappe.session.user)]


def _require_route(record, parent, route):
    from dinext_common.workflow_approval.scenarios.service import select_workflow

    validate_outcome_route(route)
    probe = frappe.get_doc(record.as_dict())
    probe.review_requested = 0
    probe.publication_status = None
    for state in {c.DRAFT, route.states[0].state, *(row.state for row in route.states if state_outcome(route, row.state))}:
        probe.workflow_state = state
        if select_workflow(probe):
            frappe.throw(_("Revision routes must require the Review Requested flag."))


def request_review(revision, request_id, expected_workflow=None, transition_uuid=None, comment=None):
    from dinext_common.workflow_approval import api
    from dinext_common.workflow_approval.engine import NoEligibleApproversError, _atomic_workflow_attempt

    parent, record = lock_revision(revision)
    require_document(parent, "edit", revision=record)
    require_revision(record, parent=parent)
    key = validated_operation("review", request_id)
    if record.review_key == key:
        return record
    assert_working(parent, record)
    if not is_unsealed_draft(record):
        frappe.throw(_("Only a working draft can be sent for review."))
    if not record.review_requested:
        frappe.throw(_("Save the review request before starting the workflow."))
    route = approval_route(parent, record)
    if not route or (expected_workflow is not None and expected_workflow != route.name):
        frappe.throw(_("The approval route has changed. Reload the document before continuing."), ApprovalRouteChanged)
    starts = _start_actions(route, record)
    selected = [row for row in starts if not transition_uuid or row.custom_transition_uuid == transition_uuid]
    if len(selected) != 1:
        frappe.throw(_("Select an available starting action for this approval route."), frappe.PermissionError)
    start = selected[0]
    verify_snapshot(parent, record)
    from dinext_dms.release import sealed_date

    record.sealed_at = now_datetime()
    record.review_key = key
    record.effective_date = sealed_date(record)
    if record.get(c.APPROVAL_ASSIGNEES) and not approver_selection.enabled(record.category):
        record.set(c.APPROVAL_ASSIGNEES, [])
    if outcome_workflow(route):
        record.publication_status = c.RELEASE_IN_REVIEW
    try:
        with _atomic_workflow_attempt(rollback_on=(_ReviewWithoutApprovers, NoEligibleApproversError)):
            with allow_revision_write(mode="request"), preparing_round(record.name):
                record.save(ignore_permissions=True)
            api.apply_workflow(
                {"doctype": c.REVISION, "name": record.name}, start.action,
                request_id=key, workflow=route.name, transition_uuid=start.custom_transition_uuid, comment=comment,
            )
            record = frappe.get_doc(c.REVISION, record.name)
            _require_actionable_review(record)
    except (_ReviewWithoutApprovers, NoEligibleApproversError):
        frappe.throw(_("No eligible approvers can advance this workflow."))
    return record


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


def _open_workflow_tasks(source, context, *, user=None, task_name=None):
    if not context.get("workflow"):
        return []
    filters = {
        "reference_doctype": source.doctype, "reference_name": source.name,
        "status": "Working", "round_status": "Open", "workflow": context["workflow"],
        "workflow_state": context["state"], "source_created_at": source.creation,
    }
    filters["workflow_process"] = context["process_id"] or ("is", "not set")
    if task_name:
        filters["name"] = task_name
    if user:
        filters["approver"] = user
    return frappe.get_all("Workflow Task", filters=filters, pluck="name")


def _require_actionable_review(source):
    if not source.review_requested:
        return

    from dinext_common.workflow_approval.scenarios.service import get_context

    context = get_context(source)
    tasks = _open_workflow_tasks(source, context)
    if tasks:
        route = frappe.get_cached_doc("Workflow", context["workflow"])
        non_decisions = [route.states[0].state, context["state"], *(
            row.state for row in route.states
            if row.get("update_field") == "approval_outcome" and row.update_value == c.WITHDRAWN
        )]
        if frappe.db.exists("Available Workflow Transitions", {
            "parenttype": "Workflow Task", "parent": ("in", tasks),
            "next_state": ("not in", non_decisions),
        }):
            return
    raise _ReviewWithoutApprovers


def has_open_transition(source, user, next_state=None):
    from dinext_common.workflow_approval.scenarios.service import get_context

    context = get_context(source)
    tasks = _open_workflow_tasks(source, context, user=user)
    if not tasks:
        return False
    available = set(frappe.get_all("Available Workflow Transitions", filters={"parent": ("in", tasks)},
                                   pluck="transition_uuid"))
    route = frappe.get_cached_doc("Workflow", context["workflow"])
    return any(row.state == context["state"] and row.custom_transition_uuid in available
               and (not next_state or row.next_state == next_state) and _matches_transition(row, source, user)
               for row in route.transitions)


def validate_vote(source, next_state):
    parent = frappe.get_doc(c.DOCUMENT, source.document, for_update=True)
    if source.docstatus == 1:
        validate_acknowledgment(source, parent, next_state)
        return
    assert_working(parent, source)
    if not source.review_requested or not source.sealed_at:
        frappe.throw(_("This revision is not awaiting an approval decision."))
    if is_outcome_review(source):
        from dinext_common.workflow_approval.scenarios.service import get_context

        require_document(parent, "read", revision=source)
        name = get_context(source).get("workflow")
        validate_outcome_route(frappe.get_cached_doc("Workflow", name) if name else None)
        if not has_open_transition(source, frappe.session.user, next_state):
            frappe.throw(_("This approval action is not assigned to you."), frappe.PermissionError)
        verify_snapshot(parent, source)
        sources = _round_sources.get()
        if sources is not None:
            sources.add(source.name)
        return
    if source.workflow_state == c.DRAFT:
        require_workflow_editor(parent, source)
    elif next_state == c.WITHDRAWN:
        require_document(parent, "edit", revision=source)
    elif not document_allowed(parent, frappe.session.user, "approve", revision=source):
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


def acknowledgment_workflow(route):
    return bool(route and route.document_type == c.REVISION and route.workflow_state_field == c.ACK_STATE)


def prepared_acknowledgment(source):
    name = source.flags.workflow_scenario_prepared_workflow
    if not name or not source.flags.workflow_scenario_prepared:
        return False
    route = frappe.get_cached_doc("Workflow", name)
    return bool(acknowledgment_workflow(route) and route.states and source.get(c.ACK_STATE) == route.states[0].state)


def _acknowledgment_rows(source, route, user, assigned, *, parent=None, include_start=False):
    if not assigned or source.docstatus != 1 or not is_published_revision(source):
        return []
    parent = parent or frappe.get_doc(c.DOCUMENT, source.document)
    if parent.get(c.EFFECTIVE) != source.name or not revision_allowed(source, user, parent=parent):
        return []
    state = source.get(c.ACK_STATE)
    if route.states and state == route.states[0].state:
        if not include_start or not document_allowed(parent, user, "edit", revision=source):
            return []
    return [
        row for row in route.transitions
        if row.state == state and row.custom_transition_uuid in assigned and _matches_transition(row, source, user)
    ]


def acknowledgment_actions(source, user, *, parent=None, task_name=None, include_start=False):
    """Intersect the current user's open Common assignments with the pinned route and live DMS access."""
    from dinext_common.workflow_approval.scenarios.service import get_context

    if source.docstatus != 1 or not is_published_revision(source):
        return []
    context = get_context(source)
    if context["state_field"] != c.ACK_STATE or not context["workflow"]:
        return []
    route = frappe.get_cached_doc("Workflow", context["workflow"])
    if not acknowledgment_workflow(route):
        return []
    tasks = _open_workflow_tasks(source, context, user=user, task_name=task_name)
    if not tasks:
        return []
    assigned = set(frappe.get_all(
        "Available Workflow Transitions",
        filters={"parenttype": "Workflow Task", "parentfield": "available_workflow_transitions", "parent": ("in", tasks)},
        pluck="transition_uuid",
    ))
    return _acknowledgment_rows(source, route, user, assigned, parent=parent, include_start=include_start)


def _validate_acknowledgment_route(route):
    if any(int(row.doc_status or 0) != 1 or row.get("update_field") for row in route.states):
        frappe.throw(_("Set Doc Status to 1 and leave Update Field blank in every acknowledgment state."))


def validate_acknowledgment(source, parent, next_state):
    from dinext_common.workflow_approval.engine import WorkflowDomainRollbackError, _current_transitions
    from dinext_common.workflow_approval.scenarios.service import is_terminal

    actions = acknowledgment_actions(source, frappe.session.user, parent=parent, include_start=True)
    choice = next((row for row in actions if row.next_state == next_state), None)
    if not choice:
        frappe.throw(_("This acknowledgment action is not available."), frappe.PermissionError)
    route = frappe.get_cached_doc("Workflow", choice.parent)
    _validate_acknowledgment_route(route)
    terminal = is_terminal(route, next_state)
    if terminal and choice.state != route.states[0].state:
        return
    probe = frappe.get_doc(source.as_dict())
    probe.set(c.ACK_STATE, next_state)
    cohorts = _current_transitions(probe, route, next_state) if not terminal else ()
    if not cohorts or any(not row["eligible_approvers"] for row in cohorts):
        frappe.throw(_("No assigned users can acknowledge this revision."), WorkflowDomainRollbackError)


def validate_acknowledgment_choice(task, source, transition):
    # Common's pre-vote domain hook receives only the destination. Two distinct actions can share it.
    from dinext_common.workflow_approval.engine import WorkflowDomainRollbackError

    if source.doctype != c.REVISION or source.docstatus != 1:
        return
    route = frappe.get_cached_doc("Workflow", task.workflow)
    if acknowledgment_workflow(route) and not _acknowledgment_rows(
        source, route, task.approver, {transition.transition_uuid}, include_start=True,
    ):
        raise WorkflowDomainRollbackError(_("This acknowledgment action is not available."))


def guard_acknowledgment_update(source, previous):
    from dinext_common.workflow_approval.scenarios.compat import transition_execution

    execution = transition_execution(source)
    if execution:
        route = frappe.get_cached_doc("Workflow", execution.workflow)
        if acknowledgment_workflow(route):
            _validate_acknowledgment_route(route)
            actions = _acknowledgment_rows(
                previous, route, frappe.session.user, {execution.uuid}, include_start=True,
            )
            if any(row.state == execution.state and row.next_state == source.get(c.ACK_STATE) for row in actions):
                return
    frappe.throw(_("Use a Workflow action to change acknowledgment state."), frappe.PermissionError)


def _revision_console_link(source):
    query = urlencode({"document": source.document, "revision": source.name})
    return get_url(f"/app/document-management-console?{query}")


def email_context(task, source):
    if source.doctype != c.REVISION:
        return {}
    route = frappe.get_cached_doc("Workflow", task.workflow)
    return {
        "document_link": (
            _revision_console_link(source) if acknowledgment_workflow(route) else get_url_to_form(c.REVISION, source.name)
        ),
        "revision_number": source.revision_number,
    }


def email_dependencies(source):
    # Immediate mail may already be queued when the route switches to a digest.
    # Include primary access in the existing mail authorization signature.
    if source.doctype == c.REVISION and source.primary_doctype and source.primary_name:
        return [(source.primary_doctype, source.primary_name)]
    return []


def workflow_email_permission(task, source, recipient):
    from dinext_common.workflow_approval.email_settings import profile_for_state

    if source.doctype != c.REVISION:
        return None
    route = frappe.get_cached_doc("Workflow", task.workflow) if task else None
    if acknowledgment_workflow(route):
        if not (
            task.approver == recipient and task.reference_doctype == c.REVISION and task.reference_name == source.name
            and acknowledgment_actions(source, recipient, task_name=task.name)
        ):
            return False
        if profile_for_state(route, task.workflow_state).mode == "Digest":
            return True
    # Immediate templates and attachments can include more than a digest row.
    with require_primary_record_read():
        return revision_allowed(source, recipient)


def acknowledgment_digest_item(task, source, recipient):
    if (
        source.doctype != c.REVISION
        or not acknowledgment_workflow(frappe.get_cached_doc("Workflow", task.workflow))
        or not workflow_email_permission(task, source, recipient)
    ):
        return {}
    return {
        "title": source.title,
        "document_number": source.document_number or "",
        "revision_number": source.revision_number,
        "link": _revision_console_link(source),
    }


def retain_history(doc, method=None):
    if doc.reference_doctype == c.REVISION and frappe.db.get_value(
        c.REVISION, doc.reference_name, "sealed_at"
    ):
        frappe.throw(_("Keep approval decisions with the sealed revision."), frappe.PermissionError)
