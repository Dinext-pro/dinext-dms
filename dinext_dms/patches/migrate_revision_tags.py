import frappe

from dinext_dms import constants as c
from dinext_dms.revision_tags import migrate_document_tags


def execute():
    link = frappe.qb.DocType(c.TAG_LINK)
    document = frappe.qb.DocType(c.DOCUMENT)
    parents = (
        frappe.qb.from_(link).join(document).on(document.name == link.parent).select(link.parent).distinct()
        .where((link.parenttype == c.DOCUMENT) & (link.parentfield == c.TAGS_FIELD)
               & (document[c.OWNER_FIELD] == c.PROVIDER)).orderby(link.parent).run(pluck=True)
    )
    for parent in parents:
        migrate_document_tags(parent)
