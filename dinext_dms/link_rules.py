"""Rules checked when a DMS record acquires a link or primary context."""

import frappe
from frappe import _
from frappe.utils import cint

from dinext_dms import constants as c
from dinext_dms.access import check_target, target_permission
from dinext_dms.target_records import target_meta


def validate_settings(settings, method=None):
    seen = set()
    for row in settings.get(c.LINK_RULES) or ():
        doctype = row.target_doctype or ""
        if doctype and not target_meta(doctype):
            frappe.throw(_("Select a DocType with independent records."))
        if row.required_permission not in ("Read", "Write"):
            frappe.throw(_("Select Read or Write for each document link rule."))
        if doctype in seen:
            frappe.throw(_("Add at most one general rule and one rule for each DocType."))
        seen.add(doctype)


def rule_for(doctype):
    if not frappe.get_meta(c.SETTINGS).has_field(c.LINK_RULES):
        return None
    settings = frappe.get_cached_doc(c.SETTINGS)
    general = None
    for row in settings.get(c.LINK_RULES) or ():
        if row.target_doctype == doctype:
            return row
        if not row.target_doctype:
            general = row
    return general


def can_link_target(target, user):
    """Apply the rule to a target that the caller already resolved for reading."""
    rule = rule_for(target.doctype)
    if not rule:
        return True
    if cint(rule.block_if_submitted) and cint(target.get("docstatus")) == 1:
        return False
    return (
        rule.required_permission == "Read"
        or (rule.required_permission == "Write" and target_permission(target, user, "write"))
    )


def check_link_target(doctype, name, *, user, creation=None):
    target = check_target(doctype, name, user=user, creation=creation)
    if target and can_link_target(target, user):
        return target
    return None
