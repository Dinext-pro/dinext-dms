"""Protect the native tag links of managed Document records."""

import frappe
from frappe import _

from dinext_dms import constants as c
from dinext_dms.access import is_managed_name


def _provider_installed():
    return frappe.get_meta(c.DOCUMENT).has_field(c.OWNER_FIELD)


def _managed_links():
    link = frappe.qb.DocType(c.TAG_LINK)
    document = frappe.qb.DocType(c.DOCUMENT)
    return (
        frappe.qb.from_(link)
        .join(document).on(document.name == link.parent)
        .select(link.name)
        .where(
            (link.parenttype == c.DOCUMENT) & (link.parentfield == c.TAGS_FIELD)
            & (document[c.OWNER_FIELD] == c.PROVIDER)
        )
    )


def is_managed_tag_link(name):
    if not name or not _provider_installed():
        return False
    link = frappe.qb.DocType(c.TAG_LINK)
    return bool(_managed_links().where(link.name == name).limit(1).run())


def tag_link_query(user=None, doctype=None):
    if (user or frappe.session.user) == "Administrator" or not _provider_installed():
        return ""
    link = frappe.qb.DocType(c.TAG_LINK)
    return link.name.notin(_managed_links()).get_sql(with_namespace=True, quote_char="`")


def guard_tag_link_write(doc, method=None, *args):
    # Check the persisted row as well, since a direct write can change its parent.
    if (
        doc.get("parenttype") == c.DOCUMENT and doc.get("parentfield") == c.TAGS_FIELD
        and is_managed_name(doc.get("parent"))
    ) or is_managed_tag_link(doc.name):
        frappe.throw(_("Document is unavailable."), frappe.PermissionError)


def guard_document_tags(doc, method=None):
    # Frappe saves child rows with db_update, so a parent save can reuse a child ID.
    names = [row.name for row in doc.get(c.TAGS_FIELD) or () if row.name]
    if names and _provider_installed():
        link = frappe.qb.DocType(c.TAG_LINK)
        if _managed_links().where(link.name.isin(names) & (link.parent != doc.name)).limit(1).run():
            frappe.throw(_("Document is unavailable."), frappe.PermissionError)
