"""Seal and activate DMS revisions under the owning Document's row lock."""

from datetime import date
from functools import partial

import frappe
from frappe import _
from frappe.utils import getdate, now_datetime

from dinext_dms import constants as c
from dinext_dms import revisions


def effective_date(value):
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(value if isinstance(value, str) else date.isoformat(value))
    except (TypeError, ValueError):
        frappe.throw(_("Enter a valid effective date."))


def sealed_date(revision):
    return effective_date(revisions.snapshot_fields(revision).get(c.EFFECTIVE_DATE))


def is_due(effective_date):
    return not effective_date or getdate(effective_date) <= getdate()


def prepare_confirmation(record):
    record.review_requested = 0
    record.workflow_state = c.SUBMITTED
    record.sealed_at = now_datetime()
    record.effective_date = sealed_date(record)
    record.publication_status = c.EFFECTIVE_STATUS if is_due(record.effective_date) else c.AWAITING_EFFECTIVE_DATE


def _deny_change():
    frappe.throw(_("Use the Documents page to change a revision."), frappe.PermissionError)


def guard_release_fields(record, old, finalizing, mode):
    """Accept only the pinned Workflow's state update or a domain lifecycle command."""
    previous = old or {}
    if (record.get("superseded_by") or "") != (previous.get("superseded_by") or ""):
        _deny_change()
    if (record.get("publication_status") or "") != (previous.get("publication_status") or ""):
        draft_request = (
            mode == "draft" and old and not old.sealed_at and not record.sealed_at
            and not old.docstatus and not record.docstatus and old.workflow_state == record.workflow_state == c.DRAFT
            and record.has_value_changed(c.REVIEW_REQUESTED)
            and (record.get("publication_status") or "") == (c.RELEASE_IN_REVIEW if record.review_requested else "")
        )
        if not draft_request and mode not in {"request", "confirm", "activate", "discard"}:
            _deny_change()
    if old and not old.sealed_at and record.sealed_at and mode:
        expected_date = sealed_date(record)
        if record.effective_date and str(record.effective_date) != str(expected_date):
            _deny_change()
        record.effective_date = expected_date
    elif str(record.effective_date or "") != str(previous.get("effective_date") or ""):
        _deny_change()

    process = None
    if old and record.sealed_at and (finalizing or (mode and record.review_requested)):
        from dinext_common.workflow_approval.scenarios import service
        from dinext_dms.approvals import outcome_workflow, state_outcome, validate_outcome_route

        process = service.active_process(record)
        if process:
            route = frappe.get_doc("Workflow", process.workflow)
            if old.get("publication_status") != c.RELEASE_IN_REVIEW and not outcome_workflow(route):
                process = None
        if not process and finalizing and old.get("publication_status") == c.RELEASE_IN_REVIEW:
            _deny_change()
        if process:
            validate_outcome_route(route)
            expected = state_outcome(route, record.workflow_state)
            if record.docstatus or (expected or "") != (record.approval_outcome or ""):
                _deny_change()
            if expected:
                from dinext_common.workflow_approval.scenarios.compat import transition_execution

                execution = transition_execution(record) if finalizing else None
                if not execution or execution.workflow != route.name or not any(
                    row.state == execution.state == old.workflow_state
                    and row.next_state == record.workflow_state
                    and row.custom_transition_uuid == execution.uuid
                    for row in route.transitions
                ):
                    _deny_change()
    if not process and (record.approval_outcome or "") != (previous.get("approval_outcome") or ""):
        _deny_change()
    return process


def publish(parent, record):
    from dinext_dms.tagging import enqueue_effective_tags

    frappe.db.set_value(c.DOCUMENT, parent.name, {
        c.WORKING: None, c.EFFECTIVE: record.name, "status": "Published", "title": record.title, "folder": record.folder,
    })
    enqueue_effective_tags(parent.name, revision=record.name)
    frappe.db.after_commit.add(partial(revisions._enqueue_index_update, record.name))


def apply_publication(record, old, mode):
    if mode == "discard":
        parent = frappe.get_doc(c.DOCUMENT, record.document, for_update=True)
        revisions.assert_working(parent, record)
        frappe.db.set_value(c.DOCUMENT, parent.name, c.WORKING, None)
        return True
    if record.publication_status == c.EFFECTIVE_STATUS and record.docstatus == 1:
        if old.docstatus == 0:
            parent = frappe.get_doc(c.DOCUMENT, record.document, for_update=True)
            revisions.assert_working(parent, record)
            publish(parent, record)
        return True
    if old.review_requested and record.approval_outcome and not old.approval_outcome:
        parent = frappe.get_doc(c.DOCUMENT, record.document, for_update=True)
        revisions.assert_working(parent, record)
        revisions.verify_snapshot(parent, record)
        if record.approval_outcome == c.APPROVED:
            if is_due(record.effective_date):
                from dinext_common.workflow_approval.scenarios.service import active_process

                process = active_process(record)
                frappe.db.before_commit.add(partial(activate_revision, record.name, process_id=process.name))
        else:
            frappe.db.set_value(c.DOCUMENT, parent.name, c.WORKING, None)
        return True
    return bool(record.review_requested or record.publication_status or record.approval_outcome)


def before_submit(record):
    """Cancel the previous edition while the successor is still a draft in the database."""
    parent = frappe.get_doc(c.DOCUMENT, record.document, for_update=True)
    revisions.assert_working(parent, record)
    revisions.verify_snapshot(parent, record)
    previous = parent.get(c.EFFECTIVE)
    if not previous or previous == record.name:
        return
    old = frappe.get_doc(c.REVISION, previous, for_update=True)
    if old.document != parent.name:
        frappe.throw(_("The effective revision belongs to a different document."))
    if old.docstatus != 1:
        return
    from dinext_common.workflow_approval.scenarios import service

    reason = _("The document revision was superseded.")
    process = service.active_process(old)
    if process:
        service._retire_process(process, reason)
        frappe.db.set_value(service.CONTEXT, process.source_key, {
            "active_process": None, "last_process": process.name,
        }, update_modified=False)
    else:
        from dinext_common.workflow_approval.engine import _cancel_round
        from dinext_dms.approvals import acknowledgment_workflow

        legacy_tasks = service._legacy_active_tasks(old)
        routes = {task.workflow for task in legacy_tasks if task.workflow}
        acknowledgment_routes = {
            name for name in routes if frappe.db.exists("Workflow", name)
            and acknowledgment_workflow(frappe.get_cached_doc("Workflow", name))
        }
        for round_id in sorted({
            task.approval_round_id for task in legacy_tasks
            if task.approval_round_id and task.workflow in acknowledgment_routes
        }):
            _cancel_round(round_id, reason)
    old.superseded_by = record.name
    old.publication_status = c.SUPERSEDED
    old.flags.ignore_permissions = True
    with revisions.allow_revision_write(mode="supersede"):
        old.cancel()


def activate_revision(name, *, process_id=None):
    parent, record = revisions.lock_revision(name)
    if (
        parent.get("is_deleted") or parent.get(c.WORKING) != name or record.docstatus or record.review_requested
        or record.publication_status != c.AWAITING_EFFECTIVE_DATE or not record.sealed_at
        or not is_due(record.effective_date)
    ):
        return False
    if record.approval_outcome == c.APPROVED:
        filters = {
            "reference_doctype": c.REVISION, "reference_name": name,
            "source_created_at": record.creation, "status": "Completed", "current_state": record.workflow_state,
        }
        if process_id:
            filters["name"] = process_id
        if not frappe.db.exists("Workflow Process", filters):
            return False
    elif record.approval_outcome or record.workflow_state != c.SUBMITTED:
        return False
    if str(record.effective_date or "") != str(sealed_date(record) or ""):
        frappe.throw(_("The saved content of this revision has changed."))
    record.publication_status = c.EFFECTIVE_STATUS
    record.flags.ignore_permissions = True
    with revisions.allow_revision_write(mode="activate"):
        record.submit()
    return True


def process_due_revision(name):
    from dinext_common.workflow_approval.engine import _atomic_workflow_attempt

    try:
        with _atomic_workflow_attempt(rollback_on=(Exception,)):
            return activate_revision(name)
    except Exception:
        frappe.log_error(title=_("Document revision activation failed"), message=frappe.get_traceback(),
                         reference_doctype=c.REVISION, reference_name=name)
        return False


def activate_due_revisions():
    """Isolate scheduled editions so an InnoDB deadlock cannot undo an earlier activation."""
    due = frappe.get_all(
        c.REVISION, filters={"docstatus": 0, "publication_status": c.AWAITING_EFFECTIVE_DATE},
        or_filters=[["effective_date", "<=", getdate()], ["effective_date", "is", "not set"]],
        pluck="name", order_by="effective_date, name",
    )
    for name in due:
        process_due_revision(name)
        frappe.db.commit()
