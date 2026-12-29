"""Revision changes and publication share a Document-first lock order."""

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import partial

import frappe
from frappe import _

from dinext_dms import constants as c
from dinext_dms.access import dms_submit_permissions, require_document, require_revision
from dinext_dms.identity import canonical_json, fingerprint

_WRITE = ContextVar("dinext_dms_revision_write", default=False)


@contextmanager
def allow_revision_write(*, mode="lifecycle"):
    token = _WRITE.set(mode)
    try:
        yield
    finally:
        _WRITE.reset(token)


def lock_revision(name):
    parent_name = frappe.db.get_value(c.REVISION, name, "document")
    if not parent_name:
        frappe.throw(_("Revision not found."), frappe.DoesNotExistError)
    return frappe.get_doc(c.DOCUMENT, parent_name, for_update=True), frappe.get_doc(
        c.REVISION, name, for_update=True
    )


def assert_working(parent, revision):
    if parent.get(c.WORKING) != revision.name or revision.document != parent.name:
        frappe.throw(_("This is no longer the working revision."))


def snapshot(parent, *, title, number, original_sha256, fields=None):
    metadata = {
        "schema": 2,
        "document": parent.name,
        "title": title,
        "document_number": number,
        "category": parent.category,
        "company": parent.get(c.COMPANY),
        "primary_doctype": parent.get(c.TARGET_DOCTYPE) or "",
        "primary_name": parent.get(c.TARGET_NAME) or "",
        "primary_creation": str(parent.get(c.TARGET_CREATION) or ""),
        "original_sha256": original_sha256,
    }
    if fields:
        metadata["fields"] = fields
    return metadata


def snapshot_fields(revision):
    metadata = frappe.parse_json(revision.metadata_snapshot) or {}
    return dict(metadata.get("fields") or {})


def revision_fields(revision):
    """Return the displayed values without changing the evidence of approval."""
    fields = {**snapshot_fields(revision), **_current_field_values(revision)}
    if "folder" in fields:
        # The immutable snapshot records the path at approval. The native Link
        # follows File rename/move, including when this revision is historical.
        fields["folder"] = revision.get("folder") or fields["folder"]
    return fields


def _current_field_values(revision):
    return dict(frappe.parse_json(revision.get("current_field_values")) or {})


def revision_text(revision, extracted):
    return revision_fields(revision).get("ocr_content", extracted) or ""


def can_edit_current_fields(parent, revision):
    return bool(
        parent.get(c.EFFECTIVE) == revision.name and revision.sealed_at and is_published_revision(revision)
    )


def save_current_fields(parent, revision, fields, *, requests=None, checklists_changed=False):
    """Update permitted mutable metadata after the caller locks and checks both records."""
    if not can_edit_current_fields(parent, revision):
        frappe.throw(_("The document changed. Reopen it before saving."), frappe.TimestampMismatchError)

    if "folder" in fields:
        revision.folder = fields["folder"] or None
    if fields:
        revision.current_field_values = canonical_json({**_current_field_values(revision), **fields})
    if requests:
        revision.update(requests)
    scope = dms_submit_permissions(revision) if checklists_changed else nullcontext()
    with allow_revision_write(mode="current_fields"), scope:
        revision.save(ignore_permissions=not checklists_changed)
    if "folder" in fields:
        parent.folder = revision.folder
        frappe.db.set_value(c.DOCUMENT, parent.name, "folder", parent.folder, update_modified=False)
    revision.add_comment("Info", _("Updated fields in the current revision."))

    if "ocr_content" in fields:
        from dinext_dms.tagging import enqueue_revision_tags

        enqueue_revision_tags(parent.name, revision=revision.name)
        frappe.db.after_commit.add(partial(_enqueue_index_update, revision.name))


def guard_current_fields(revision):
    """Protect the field even through the native update-after-submit entry point."""
    before = revision.get_doc_before_save()
    if before and revision.docstatus == before.docstatus == 1 and (
        any(revision.has_value_changed(key) for key in c.WORKFLOW_REQUEST_FIELDS)
        and _WRITE.get() != "current_fields"
    ):
        frappe.throw(_("Use the Documents page to change a revision."), frappe.PermissionError)
    if before and revision.get("folder") != before.get("folder") and _WRITE.get() not in {"current_fields", "draft"}:
        frappe.throw(_("Use the Documents page to change a revision."), frappe.PermissionError)
    previous = before.get("current_field_values") if before else None
    if (revision.get("current_field_values") or "") != (previous or "") and _WRITE.get() != "current_fields":
        frappe.throw(_("Use the Documents page to change a revision."), frappe.PermissionError)


def write_snapshot(parent, revision, fields):
    revision.folder = fields.get("folder") or None
    metadata = snapshot(
        parent, title=revision.title, number=revision.document_number or "",
        original_sha256=revision.original_sha256, fields=fields,
    )
    revision.metadata_snapshot = canonical_json(metadata)
    revision.content_fingerprint = fingerprint(metadata)


def read_original(revision):
    from dinext_dms.storage import read_blob, version_for

    version = version_for(revision.document, revision.source_version_id)
    if version.file_checksum != revision.original_sha256 or version.original_id != revision.original_file:
        frappe.throw(_("The original does not match this revision."))
    return version.file_name, read_blob(version.name, "original", version.file_checksum, expected_size=version.file_size)


def verify_snapshot(parent, revision):
    expected = snapshot(
        parent,
        title=revision.title,
        number=revision.document_number or "",
        original_sha256=revision.original_sha256,
        fields=snapshot_fields(revision),
    )
    if frappe.parse_json(revision.metadata_snapshot).get("schema") == 1:
        expected.update(schema=1, management_mode=parent.get(c.MANAGEMENT_MODE))
    if revision.metadata_snapshot != canonical_json(expected) or revision.content_fingerprint != fingerprint(
        expected
    ):
        frappe.throw(_("The saved content of this revision has changed."))
    read_original(revision)


def display_state(revision):
    publication = revision.get("publication_status")
    if publication in {c.RELEASE_IN_REVIEW, c.EFFECTIVE_STATUS}:
        return revision.workflow_state
    return publication or revision.workflow_state


def is_unsealed_draft(revision):
    return (
        not revision.docstatus and not revision.sealed_at and not revision.get("approval_outcome")
        and revision.get("publication_status") in (None, "", c.RELEASE_IN_REVIEW)
    )


def update_draft_requests(revision, requests):
    revision.update(requests)
    if c.REVIEW_REQUESTED in requests:
        revision.publication_status = c.RELEASE_IN_REVIEW if revision.review_requested else None
        if not revision.review_requested:
            revision.workflow_state = c.DRAFT


def can_discard_revision(revision):
    if revision.docstatus or (revision.review_requested and revision.sealed_at):
        return False
    if revision.get("publication_status") == c.AWAITING_EFFECTIVE_DATE:
        return bool(revision.sealed_at)
    return is_unsealed_draft(revision)


def is_published_revision(revision):
    if revision.get("publication_status"):
        return revision.publication_status == c.EFFECTIVE_STATUS and revision.docstatus == 1
    if revision.get("review_requested") or revision.get("approval_outcome"):
        return False
    if revision.workflow_state == c.SUBMITTED:
        return revision.docstatus == 1
    if revision.workflow_state == c.REGISTERED:
        return revision.docstatus == 0
    return revision.workflow_state == c.APPROVED and revision.docstatus in (0, 1)


def was_published(revision):
    return is_published_revision(revision) or bool(
        revision.docstatus == 2 and revision.get("publication_status") == c.SUPERSEDED and revision.get("superseded_by")
    )


def guard_assigned_approvers(revision, old):
    from dinext_dms.approver_selection import assigned_users

    if assigned_users(revision) != assigned_users(old):
        frappe.throw(_("The assigned approvers are maintained by the server."), frappe.PermissionError)


def validate_revision(revision):
    guard_current_fields(revision)
    old = revision.get_doc_before_save()
    finalizing = bool(frappe.flags.in_dinext_workflow_finalization and old and old.review_requested)
    if not (_WRITE.get() or finalizing):
        frappe.throw(_("Use the Documents page to change a revision."), frappe.PermissionError)
    from dinext_dms import approver_selection, release
    from dinext_dms.approvals import prepared_acknowledgment

    outcome_process = release.guard_release_fields(revision, old, finalizing, _WRITE.get())
    from dinext_dms.checklists import preserve_snapshot

    preserve_snapshot(revision, old)
    if not old:
        revision.folder = snapshot_fields(revision).get("folder") or None
        if revision.workflow_state != c.DRAFT or revision.sealed_at or revision.docstatus:
            frappe.throw(_("A new revision must start as a draft."))
        approver_selection.sync_draft(revision)
        return

    protected = (
        "owner",
        "document",
        "source_version_id",
        "original_file",
        "original_sha256",
        "title",
        "document_number",
        "metadata_snapshot",
        "content_fingerprint",
        "revision_number",
        "management_mode",
        "company",
        "category",
        "predecessor",
        "ingest_key",
        "ingest_fingerprint",
        "primary_doctype",
        "primary_name",
        "primary_creation",
        "source_evidence",
        "source_attachment_key",
        c.ACK_STATE,
    )
    draft_edit = _WRITE.get() == "draft" and is_unsealed_draft(old) and is_unsealed_draft(revision)
    if draft_edit:
        approver_selection.sync_draft(revision)
        protected = tuple(field for field in protected if field not in {
            "title", "document_number", "metadata_snapshot", "content_fingerprint",
        })
    elif not (_WRITE.get() == "request" and not old.sealed_at and not revision.get(c.APPROVAL_ASSIGNEES)):
        guard_assigned_approvers(revision, old)
    if (
        _WRITE.get() and old.docstatus == 0 and revision.docstatus == 1
        and (revision.workflow_state == c.SUBMITTED or revision.get("publication_status") == c.EFFECTIVE_STATUS)
        and not old.get(c.ACK_STATE)
        and prepared_acknowledgment(revision)
    ):
        # The Workflow engine can prepare acknowledgment on the first Submit.
        protected = tuple(field for field in protected if field != c.ACK_STATE)
    if any(revision.get(field) != old.get(field) for field in protected):
        frappe.throw(_("Create a new revision to change the file or its approval details."))
    if revision.has_value_changed(c.ACK_REQUESTED) and _WRITE.get() != "draft":
        frappe.throw(_("Use the Documents page to change a revision."), frappe.PermissionError)
    if old.sealed_at and revision.sealed_at != old.sealed_at:
        frappe.throw(_("A sealed revision cannot be reopened."))
    if outcome_process:
        if revision.approval_outcome:
            revision.review_requested = 0
            if revision.approval_outcome == c.APPROVED:
                revision.publication_status = c.AWAITING_EFFECTIVE_DATE
            else:
                revision.publication_status = c.WITHDRAWN if revision.approval_outcome == c.WITHDRAWN else None
        return
    if draft_edit or _WRITE.get() in {"activate", "confirm", "discard"} or (
        _WRITE.get() == "request" and revision.publication_status == c.RELEASE_IN_REVIEW
    ):
        return
    if old.workflow_state in c.TERMINAL and (
        revision.workflow_state != old.workflow_state or revision.review_requested
    ):
        frappe.throw(_("This revision already has a final decision."))
    if finalizing and revision.workflow_state in {c.DRAFT, c.REGISTERED, c.SUBMITTED}:
        frappe.throw(_("The workflow must create a successor when rework is required."))
    if revision.workflow_state in c.TERMINAL:
        revision.review_requested = 0


def publish_revision(revision):
    old = revision.get_doc_before_save()
    if not old:
        return
    from dinext_dms import release

    if release.apply_publication(revision, old, _WRITE.get()):
        return
    if old.workflow_state == revision.workflow_state or revision.workflow_state not in c.TERMINAL:
        return
    discarded = _WRITE.get() and old.workflow_state == c.DRAFT and revision.workflow_state == c.WITHDRAWN
    if not revision.sealed_at and not discarded:
        frappe.throw(_("Seal the revision before taking a final decision."))
    parent = frappe.get_doc(c.DOCUMENT, revision.document, for_update=True)
    assert_working(parent, revision)
    if revision.workflow_state == c.REGISTERED:
        frappe.throw(_("New revisions must be submitted to publish them."))
    if revision.workflow_state in {c.APPROVED, c.SUBMITTED}:
        if revision.workflow_state == c.APPROVED and not frappe.flags.in_dinext_workflow_finalization:
            frappe.throw(_("Only the final Dinext approval can publish this revision."))
        if revision.workflow_state == c.SUBMITTED and not (revision.docstatus == 1 and _WRITE.get()):
            frappe.throw(_("Submit the working revision to publish it."))
        verify_snapshot(parent, revision)
        release.publish(parent, revision)
    else:
        frappe.db.set_value(c.DOCUMENT, parent.name, c.WORKING, None)


def _enqueue_index_update(revision_name):
    from dinext_dms.semantic import enqueue_revision

    enqueue_revision(revision_name)
    try:
        frappe.enqueue("dinext_dms.search.index_revision", queue="short", revision_name=revision_name)
    except Exception:
        frappe.logger("dinext_dms").exception("Could not queue an effective revision index update")


def prepare_direct_submit(parent, record):
    from dinext_dms.approvals import ApprovalRouteChanged, approval_route

    require_revision(record, parent=parent)
    assert_working(parent, record)
    if not is_unsealed_draft(record):
        frappe.throw(_("Only a working draft can be submitted."))
    record.check_permission("write")
    record.check_permission("submit")
    if approval_route(parent, record, validate=False):
        frappe.throw(_("This revision requires approval. Reload the document to start review."), ApprovalRouteChanged)
    verify_snapshot(parent, record)


def submit_revision(revision, request_id):
    from dinext_dms.ingestion import validated_operation

    parent, record = lock_revision(revision)
    key = validated_operation("submit", request_id)
    if record.register_key == key and record.publication_status == c.AWAITING_EFFECTIVE_DATE:
        from dinext_dms.access import document_allowed

        user = frappe.session.user
        if document_allowed(parent, user, "register", revision=record) and all(
            frappe.has_permission(c.REVISION, right, user=user, ignore_share_permissions=True)
            for right in ("write", "submit")
        ):
            return record
    require_revision(record, parent=parent)
    if record.register_key == key:
        return record
    from dinext_dms.release import prepare_confirmation

    with dms_submit_permissions(record):
        prepare_direct_submit(parent, record)
        prepare_confirmation(record)
        with allow_revision_write(mode="confirm"):
            if record.publication_status == c.AWAITING_EFFECTIVE_DATE:
                record.save()
            else:
                record.submit()
    # Frappe checks the caller's field permissions during Submit. The key belongs to the server.
    frappe.db.set_value(c.REVISION, record.name, "register_key", key, update_modified=False)
    record.register_key = key
    return record


@contextmanager
def standard_submit(revision):
    """Check native Submit before Frappe takes its revision row lock."""
    if revision.docstatus != 1 or _WRITE.get() or frappe.flags.in_dinext_workflow_finalization or revision.is_new():
        yield
        return
    parent, source = lock_revision(revision.name)
    if source.docstatus == 1:
        yield
        return
    prepare_direct_submit(parent, source)
    if revision.workflow_state not in {source.workflow_state, c.SUBMITTED} or any(
        revision.get(field) != source.get(field)
        for field in (*c.WORKFLOW_REQUEST_FIELDS, "sealed_at", "review_key", "register_key",
                      "approval_outcome", "publication_status", "effective_date", "superseded_by")
    ):
        frappe.throw(_("Submit the unchanged working draft."))
    from dinext_dms.release import prepare_confirmation

    # A native form omits these restricted fields. Use the locked revision.
    revision.metadata_snapshot = source.metadata_snapshot
    revision.folder = source.folder
    revision.set(c.APPROVAL_ASSIGNEES, [row.as_dict() for row in source.get(c.APPROVAL_ASSIGNEES) or ()])
    prepare_confirmation(revision)
    if revision.publication_status == c.AWAITING_EFFECTIVE_DATE:
        revision.docstatus = 0
    with allow_revision_write(mode="confirm"):
        yield


def register_archive(revision, request_id):
    return submit_revision(revision, request_id)


def require_workflow_editor(parent, revision):
    actor = frappe.session.user
    require_document(parent, "edit", revision=revision)
    if actor != "Administrator" and actor != revision.owner:
        frappe.throw(_("Only the author can submit this revision."), frappe.PermissionError)


def backfill_revision_folders(apply=False, document=None):
    """Preview or initialize the folder Link on editions saved before it existed."""
    from frappe.utils import cint

    frappe.only_for("System Manager")
    apply = bool(cint(apply))
    report = {"scanned": 0, "pending": 0, "missing_folders": 0, "updated": 0}
    scope = {"document": document} if document else {}
    after = ""
    while rows := frappe.get_all(
        c.REVISION, filters={**scope, "name": [">", after], "folder": ["is", "not set"]},
        fields=["name", "metadata_snapshot", "current_field_values"], order_by="name", limit=200,
    ):
        after = rows[-1].name
        report["scanned"] += len(rows)
        for row in rows:
            historical = {**snapshot_fields(row), **_current_field_values(row)}.get("folder")
            if not historical:
                continue
            if apply:
                current = frappe.get_doc(c.REVISION, row.name, for_update=True)
                if current.folder:
                    continue
                historical = {**snapshot_fields(current), **_current_field_values(current)}.get("folder")
                if not historical:
                    continue
            report["pending"] += 1
            if not frappe.db.exists("File", {"name": historical, "is_folder": 1}):
                # Preserve the missing location so the catalogue cannot expose it at root.
                report["missing_folders"] += 1
            if apply:
                frappe.db.set_value(c.REVISION, row.name, "folder", historical, update_modified=False)
                report["updated"] += 1
    return report
