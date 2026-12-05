"""Rules checked when a DMS record acquires a link or primary context."""

import frappe
from frappe import _
from frappe.utils import cint

from dinext_dms import constants as c
from dinext_dms.access import check_target, target_company_mapping, target_permission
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
        path = (row.get("company_field_path") or "").strip()
        if path:
            if not doctype:
                frappe.throw(_("Set a company field path only on a rule for a specific DocType."))
            if not company_field_path(target_meta(doctype), path):
                frappe.throw(_(
                    "Company field path for {0} must end in a Link to Company and may follow one Link."
                ).format(_(doctype)))
            row.company_field_path = path


def company_field_path(meta, path):
    parts = path.split(".")
    if len(parts) not in (1, 2) or not meta:
        return None
    field = meta.get_field(parts[0])
    if not field or field.fieldtype != "Link" or field.is_virtual:
        return None
    if len(parts) == 1:
        return (field,) if field.options == "Company" else None
    linked = target_meta(field.options)
    company = linked.get_field(parts[1]) if linked else None
    if company and company.fieldtype == "Link" and company.options == "Company" and not company.is_virtual:
        return field, company
    return None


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


def can_link_target(target, user, *, company=None):
    """Apply the rule to a target that the caller already resolved for reading."""
    doctypes = [target.doctype]
    if target.doctype == "File" and target.attached_to_doctype and target.attached_to_name:
        doctypes.append(target.attached_to_doctype)
    if not link_doctypes_allowed(*doctypes):
        return False
    rule = rule_for(target.doctype)
    if rule:
        if cint(rule.block_if_submitted) and cint(target.get("docstatus")) == 1:
            return False
        if rule.required_permission != "Read" and (
            rule.required_permission != "Write" or not target_permission(target, user, "write")
        ):
            return False
    path = rule.get("company_field_path") if rule else None
    mapped_company, unresolved = target_company_mapping(target, path)
    return not unresolved and (company is None or mapped_company in (None, company))


def check_link_target(doctype, name, *, user, creation=None, company=None):
    target = check_target(doctype, name, user=user, creation=creation)
    if target and can_link_target(target, user, company=company):
        return target
    return None


def validate_native_context(doc, method=None):
    if doc.get(c.OWNER_FIELD) or not doc.party_type or not doc.party_name:
        return
    if doc.has_value_changed("party_type") or doc.has_value_changed("party_name"):
        if not check_link_target(doc.party_type, doc.party_name, user=frappe.session.user):
            frappe.throw(_("You cannot add documents to this context."), frappe.PermissionError)
