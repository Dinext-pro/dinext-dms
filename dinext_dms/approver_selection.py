"""Resolve the approvers saved with a working revision."""

import frappe
from frappe import _
from frappe.utils import cint

from dinext_dms import constants as c
from dinext_dms.revisions import snapshot_fields


def enabled(category):
    override = frappe.get_cached_value(c.CATEGORY, category, c.APPROVAL_SELECTION_POLICY) if category else None
    if override in {"Enabled", "Disabled"}:
        return override == "Enabled"
    return bool(cint(frappe.db.get_single_value(c.SETTINGS, c.APPROVAL_SELECTION_ENABLED)))


def member_query(user=None, doctype=None):
    # The same child DocType is used by the ordinary User Group form.
    if user == "Administrator":
        return ""
    return f"`tabUser Group Member`.`parenttype` <> {frappe.db.escape(c.REVISION)}"


def _names(data, field, link):
    return {row.get(link) for row in data.get(field) or () if row.get(link)}


def check_links(values):
    for field, doctype, link in (
        (c.APPROVAL_USERS, "User", "user"),
        (c.APPROVAL_GROUPS, "User Group", "user_group"),
        (c.APPROVAL_DEPARTMENTS, "Department", "department"),
    ):
        for name in _names(values, field, link):
            if not any(
                frappe.has_permission(doctype, right, doc=name, ignore_share_permissions=True)
                for right in ("select", "read")
            ):
                frappe.throw(_("One of the selected approver records is unavailable."), frappe.PermissionError)


def _expand(groups, departments):
    expanded = set()
    if groups:
        expanded.update(frappe.get_all(
            "User Group Member",
            filters={"parenttype": "User Group", "parentfield": "user_group_members", "parent": ("in", sorted(groups))},
            pluck="user",
        ))
    if departments:
        expanded.update(frappe.get_all(
            "Employee", filters={"status": "Active", "department": ("in", sorted(departments)), "user_id": ("is", "set")},
            pluck="user_id",
        ))
    return expanded - {None, ""}


def draft_users(revision):
    fields = snapshot_fields(revision)
    users = _names(fields, c.APPROVAL_USERS, "user")
    groups = _names(fields, c.APPROVAL_GROUPS, "user_group")
    departments = _names(fields, c.APPROVAL_DEPARTMENTS, "department")
    if not (users or groups or departments) or not enabled(revision.category):
        return []
    candidates = (users | _expand(groups, departments)) - {"Guest"}
    if not candidates:
        return []
    return sorted(set(frappe.get_all(
        "User", filters={"name": ("in", sorted(candidates)), "enabled": 1, "user_type": "System User"}, pluck="name",
    )))


def assigned_users(revision):
    return [row.user for row in revision.get(c.APPROVAL_ASSIGNEES) or ()]


def sync_draft(revision):
    users = draft_users(revision)
    if users != assigned_users(revision):
        revision.set(c.APPROVAL_ASSIGNEES, [{"user": user} for user in users])
