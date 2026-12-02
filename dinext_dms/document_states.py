"""Install missing Document States through Frappe's customizable metadata."""

import frappe

from dinext_dms import constants as c

DEFAULT_DOCUMENT_STATES = {
    c.DRAFT: "Gray",
    "Obsolete": "Gray",
    c.AWAITING_EFFECTIVE_DATE: "Orange",
    c.SUPERSEDED: "Gray",
    c.EFFECTIVE_STATUS: "Green",
    c.PENDING: "Orange",
    "Published": "Green",
    c.REGISTERED: "Green",
    c.SUBMITTED: "Green",
    c.APPROVED: "Green",
    c.REJECTED: "Red",
    c.WITHDRAWN: "Red",
}


def configure_document_states():
    states = frappe.get_meta(c.DOCUMENT, cached=False).states
    configured = {state.title for state in states}
    missing = [(title, color) for title, color in DEFAULT_DOCUMENT_STATES.items() if title not in configured]
    for idx, (title, color) in enumerate(missing, start=len(states) + 1):
        frappe.get_doc({
            "doctype": "DocType State",
            "parent": c.DOCUMENT,
            # Match Customize Form storage so Meta does not load the custom row twice.
            "parenttype": "Customize Form",
            "parentfield": "states",
            "custom": 1,
            "idx": idx,
            "title": title,
            "color": color,
        }).insert(ignore_permissions=True)
    if missing:
        frappe.clear_cache(doctype=c.DOCUMENT)
