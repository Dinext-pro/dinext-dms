"""Integrate the standard checklist editor with DMS revision ownership."""

from contextlib import contextmanager

import frappe

from dinext_common.checklists import api, model
from dinext_common.checklists.schema import ITEMS, LISTS, is_host
from dinext_dms import constants as c, revisions
from dinext_dms.access import (
    dms_submit_permissions, document_allowed, read_catalog_record, require_document, require_revision, revision_allowed,
)

CHANGE = "dinext_checklist_changes"
SNAPSHOT = "dinext_checklist_snapshot"


def permission(revision):
    parent = read_catalog_record(c.DOCUMENT, revision.document)
    user = frappe.session.user
    read = revision_allowed(revision, user, parent=parent)
    edit = read and document_allowed(parent, user, "edit", revision=revision) and (
        (parent.get(c.WORKING) == revision.name and revisions.is_unsealed_draft(revision))
        or revisions.can_edit_current_fields(parent, revision)
    )
    return {"read": bool(read), "edit": bool(edit), "managed": True}


@contextmanager
def write_context(name):
    parent, revision = revisions.lock_revision(name)
    require_document(parent, "edit", revision=revision)
    require_revision(revision, parent=parent)
    if not permission(revision)["edit"]:
        model.deny_edit()
    mode = "current_fields" if revision.docstatus == 1 else "draft"
    with revisions.allow_revision_write(mode=mode), dms_submit_permissions(revision):
        yield


def projection(revision):
    if not is_host(revision.meta):
        return None
    with dms_submit_permissions(revision):
        access = model.rights(revision)
        if access["read"]:
            result = api._detail(revision, access)
            if result["summary"]["count"] or result["summary"]["can_add"] or result["has_history"]:
                return {**result, "target": {"doctype": c.REVISION, "name": revision.name}}
    return None


def carry_forward(revision, source):
    if source:
        model.carry_forward(source, revision)


def preserve_snapshot(revision, before):
    previous = before.get(SNAPSHOT) if before else None
    revision.set(SNAPSHOT, previous)
    if before and revision.sealed_at and not before.sealed_at and before.get(LISTS):
        revision.set(SNAPSHOT, frappe.as_json({
            LISTS: [row.get_valid_dict() for row in before.get(LISTS)],
            ITEMS: [row.get_valid_dict() for row in before.get(ITEMS)],
        }, indent=None, ensure_ascii=False))


def apply_changes(revision, data):
    with dms_submit_permissions(revision):
        api.apply_changes(revision, data)


def save_revision(revision, mode):
    with revisions.allow_revision_write(mode=mode), dms_submit_permissions(revision):
        revision.save()
