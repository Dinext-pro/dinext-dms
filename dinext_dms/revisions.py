"""Revision changes and publication share a Document-first lock order."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial

import frappe
from frappe import _
from frappe.utils import now_datetime

from dinext_dms import constants as c
from dinext_dms.access import require_document, require_revision
from dinext_dms.identity import canonical_json, fingerprint

_WRITE = ContextVar("dinext_dms_revision_write", default=False)


@contextmanager
def allow_revision_write(*, edit_draft=False):
    token = _WRITE.set("draft" if edit_draft else True)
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
        "schema": 1,
        "document": parent.name,
        "title": title,
        "document_number": number,
        "category": parent.category,
        "company": parent.get(c.COMPANY),
        "management_mode": parent.get(c.MANAGEMENT_MODE),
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


def revision_text(revision, extracted):
    return snapshot_fields(revision).get("ocr_content", extracted) or ""


def write_snapshot(parent, revision, fields):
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
    return version.file_name, read_blob(version.name, "original", version.file_checksum)


def verify_snapshot(parent, revision):
    expected = snapshot(
        parent,
        title=revision.title,
        number=revision.document_number or "",
        original_sha256=revision.original_sha256,
        fields=snapshot_fields(revision),
    )
    if revision.metadata_snapshot != canonical_json(expected) or revision.content_fingerprint != fingerprint(
        expected
    ):
        frappe.throw(_("The saved content of this revision has changed."))
    read_original(revision)


def validate_revision(revision):
    old = revision.get_doc_before_save()
    finalizing = bool(frappe.flags.in_dinext_workflow_finalization and old and old.review_requested)
    submitting = bool(old and not old.docstatus and revision.docstatus == 1)
    if not (_WRITE.get() or finalizing or submitting):
        frappe.throw(_("Use the Documents page to change a revision."), frappe.PermissionError)
    if not old:
        if revision.workflow_state != c.DRAFT or revision.sealed_at:
            frappe.throw(_("A new revision must start as a draft."))
        return

    protected = (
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
    if (
        _WRITE.get() == "draft" and old.workflow_state == revision.workflow_state == c.DRAFT
        and not old.sealed_at and not old.review_requested and not old.docstatus and not revision.docstatus
    ):
        protected = tuple(field for field in protected if field not in {
            "title", "document_number", "metadata_snapshot", "content_fingerprint",
        })
    if any(revision.get(field) != old.get(field) for field in protected):
        frappe.throw(_("Create a new revision to change the file or its approval details."))
    if old.sealed_at and revision.sealed_at != old.sealed_at:
        frappe.throw(_("A sealed revision cannot be reopened."))
    if old.workflow_state in c.TERMINAL and (
        revision.workflow_state != old.workflow_state or revision.review_requested
    ):
        frappe.throw(_("This revision already has a final decision."))
    if finalizing and revision.workflow_state in {c.DRAFT, c.REGISTERED}:
        frappe.throw(_("The workflow must create a successor when rework is required."))
    if revision.workflow_state in c.TERMINAL:
        revision.review_requested = 0


def publish_revision(revision):
    old = revision.get_doc_before_save()
    if not old or old.workflow_state == revision.workflow_state:
        return
    mode = revision.management_mode
    if revision.workflow_state not in c.TERMINAL:
        return
    discarded = _WRITE.get() and old.workflow_state == c.DRAFT and revision.workflow_state == c.WITHDRAWN
    if not revision.sealed_at and not discarded:
        frappe.throw(_("Seal the revision before taking a final decision."))
    parent = frappe.get_doc(c.DOCUMENT, revision.document, for_update=True)
    assert_working(parent, revision)
    updates = {c.WORKING: None}
    if revision.workflow_state in {c.APPROVED, c.REGISTERED}:
        if revision.workflow_state == c.APPROVED and not (
            mode == c.CONTROLLED and frappe.flags.in_dinext_workflow_finalization
        ):
            frappe.throw(_("Only the final Dinext approval can publish this revision."))
        if revision.workflow_state == c.REGISTERED and not (mode == c.ARCHIVE and _WRITE.get()):
            frappe.throw(_("Only archive registration can publish this revision."))
        verify_snapshot(parent, revision)
        updates.update(
            {
                c.EFFECTIVE: revision.name,
                "status": "Published",
                "title": revision.title,
            }
        )
    frappe.db.set_value(c.DOCUMENT, parent.name, updates)
    if updates.get(c.EFFECTIVE):
        frappe.db.after_commit.add(partial(_enqueue_index_update, revision.name))


def _enqueue_index_update(revision_name):
    from dinext_dms.semantic import enqueue_revision

    enqueue_revision(revision_name)
    try:
        frappe.enqueue("dinext_dms.search.index_revision", queue="short", revision_name=revision_name)
    except Exception:
        frappe.logger("dinext_dms").exception("Could not queue an effective revision index update")


def register_archive(revision, request_id):
    from dinext_dms.ingestion import validated_operation

    parent, record = lock_revision(revision)
    require_document(parent, "register")
    require_revision(record, parent=parent)
    key = validated_operation("register", request_id)
    if record.register_key == key:
        return record
    assert_working(parent, record)
    if record.management_mode != c.ARCHIVE or record.workflow_state != c.DRAFT or record.sealed_at:
        frappe.throw(_("Only an archive draft can be registered."))
    verify_snapshot(parent, record)
    record.register_key = key
    record.workflow_state = c.REGISTERED
    record.sealed_at = now_datetime()
    with allow_revision_write():
        record.save(ignore_permissions=True)
    return record


def require_workflow_editor(parent, revision):
    actor = frappe.session.user
    require_document(parent, "edit")
    if actor != "Administrator" and actor != revision.owner:
        frappe.throw(_("Only the author can submit this revision."), frappe.PermissionError)
