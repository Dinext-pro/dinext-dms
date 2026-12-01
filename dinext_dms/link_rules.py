"""Rules checked when a DMS record acquires a link or primary context."""

import frappe
from frappe import _
from frappe.utils import cint

from dinext_dms import constants as c
from dinext_dms.access import check_target, target_permission
from dinext_dms.target_records import target_meta


def validate_settings(settings, method=None):
    selected = set()
    for row in settings.get(c.LINK_DOCTYPES) or ():
        if not target_meta(row.document_type):
            frappe.throw(_("Select a DocType with independent records."))
        if row.document_type in selected:
            frappe.throw(_("Select each DMS link DocType once."))
        selected.add(row.document_type)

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


def allowed_link_doctypes():
    settings = frappe.get_cached_doc(c.SETTINGS)
    return {row.document_type for row in settings.get(c.LINK_DOCTYPES) or ()}


def link_doctypes_allowed(*doctypes):
    allowed = allowed_link_doctypes()
    return not allowed or allowed.issuperset(doctypes)


def can_link_target(target, user):
    """Apply the rule to a target that the caller already resolved for reading."""
    doctypes = [target.doctype]
    if target.doctype == "File" and target.attached_to_doctype and target.attached_to_name:
        doctypes.append(target.attached_to_doctype)
    if not link_doctypes_allowed(*doctypes):
        return False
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


def validate_native_context(doc, method=None):
    if doc.get(c.OWNER_FIELD) or not doc.party_type or not doc.party_name:
        return
    if doc.has_value_changed("party_type") or doc.has_value_changed("party_name"):
        if not check_link_target(doc.party_type, doc.party_name, user=frappe.session.user):
            frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
