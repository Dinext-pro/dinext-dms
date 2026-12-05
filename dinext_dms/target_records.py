"""Resolve installed DocTypes and the stable creation time of a reference target."""

import frappe


def target_meta(doctype):
    if not isinstance(doctype, str) or not doctype or not frappe.db.exists("DocType", doctype):
        return None
    meta = frappe.get_meta(doctype)
    if meta.name == doctype and not meta.istable:
        return meta
    return None


def company_links(meta):
    """Find real Link fields that identify a company."""
    return tuple(
        field for field in meta.get_link_fields()
        if field.options == "Company" and not field.is_virtual
    ) if meta else ()


def target_creation(target):
    if target.meta.issingle:
        return target.meta.creation
    return target.get("creation")
