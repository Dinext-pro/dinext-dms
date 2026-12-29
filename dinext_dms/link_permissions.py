"""Keep managed documents out of standard Frappe search and link lookups."""

import frappe
from frappe import client
from frappe.desk import search
from frappe.utils import global_search

from document_management.frappe_document_management.utils.document_provider import standalone_filters

from dinext_dms import constants as c
from dinext_dms.access import PROTECTED_DOCTYPES, is_managed_name, require_no_protected_shares
from dinext_dms.tag_links import is_managed_tag_link


_PICKER_TYPES = "dinext_dms.target_picker.search_types"
_PICKER_RECORDS = "dinext_dms.target_picker.search_records"
_PICKER_QUERIES = {_PICKER_TYPES, _PICKER_RECORDS}
_FOLDER_PICKER = "dinext_dms.folders.get_folder_options"


def _protected(doctype):
    from dinext_dms.scope_access import FOLDER_ACCESS

    return doctype == FOLDER_ACCESS or (frappe.session.user != "Administrator" and doctype in PROTECTED_DOCTYPES)


def _fallback(method, original):
    endpoint = f"{original.__module__}.{original.__name__}"
    overrides = frappe.get_hooks("override_whitelisted_methods", {}).get(endpoint, [])
    # Preserve, for example, the existing Workflow Task search on integrated sites.
    for path in reversed(overrides):
        if path != f"{method.__module__}.{method.__name__}":
            return frappe.get_attr(path)
    return original


def _check_record(doctype, name):
    from dinext_dms import file_access, scope_access

    if doctype == scope_access.FOLDER_ACCESS:
        scope_access.unavailable()
    if doctype == "File" and frappe.db.exists(doctype, name):
        record = frappe.get_doc(doctype, name)
        if file_access.permission(record, "read") is False:
            raise frappe.PermissionError
    if doctype in {"Document Chat Session", "Document Chat Message"}:
        from dinext_dms.chat_storage import record_provider

        if record_provider(doctype, name):
            raise frappe.PermissionError
    if frappe.session.user != "Administrator" and (
        (doctype == c.DOCUMENT and is_managed_name(name))
        or (doctype == c.TAG_LINK and is_managed_tag_link(name))
    ):
        raise frappe.PermissionError
    if not _protected(doctype):
        return
    try:
        doc = frappe.get_doc(doctype, name)
        if doc.has_permission("read"):
            return
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
    raise frappe.PermissionError


@frappe.whitelist()
def search_link(
    doctype: str,
    txt: str,
    query: str | None = None,
    filters: str | dict | list | None = None,
    page_length: int = 10,
    searchfield: str | None = None,
    reference_doctype: str | None = None,
    ignore_user_permissions: bool = False,
):
    if query not in _PICKER_QUERIES and doctype not in {c.DOCUMENT, "File"} and not _protected(doctype):
        return _fallback(search_link, search.search_link)(
            doctype, txt, query=query, filters=filters, page_length=page_length, searchfield=searchfield,
            reference_doctype=reference_doctype, ignore_user_permissions=ignore_user_permissions,
        )

    rows = search_widget(
        doctype,
        txt.strip(),
        query=query,
        filters=filters,
        page_length=page_length,
        searchfield=searchfield,
        reference_doctype=reference_doctype,
        ignore_user_permissions=ignore_user_permissions,
    )
    return search.build_for_autosuggest(rows, doctype=doctype)


@frappe.whitelist()
def search_widget(
    doctype: str,
    txt: str,
    query: str | None = None,
    searchfield: str | None = None,
    start: int = 0,
    page_length: int = 10,
    filters: str | dict | list | None = None,
    filter_fields: str | None = None,
    as_dict: bool = False,
    reference_doctype: str | None = None,
    ignore_user_permissions: bool = False,
):
    if query in _PICKER_QUERIES:
        from dinext_dms.target_picker import search_records, search_types

        picker = search_types if query == _PICKER_TYPES else search_records
        values = picker(doctype, txt, searchfield or "name", start, page_length, filters)
        return [{"name": row[0]} for row in values] if as_dict else values
    from dinext_dms.scope_access import FOLDER_ACCESS

    if doctype == FOLDER_ACCESS:
        return []
    implementation = search.search_widget
    protected = _protected(doctype)
    if protected:
        require_no_protected_shares((doctype,))
    if protected or doctype in {c.DOCUMENT, "File"}:
        if not frappe.has_permission(doctype, "select") and not frappe.has_permission(doctype, "read"):
            return []
        if not (doctype == "File" and query == _FOLDER_PICKER):
            query = None
        ignore_user_permissions = False
    else:
        implementation = _fallback(search_widget, implementation)

    return implementation(
        doctype, txt, query=query, searchfield=searchfield, start=start, page_length=page_length,
        filters=filters, filter_fields=filter_fields, as_dict=as_dict, reference_doctype=reference_doctype,
        ignore_user_permissions=ignore_user_permissions,
    )


@frappe.whitelist()
def get_link_title(doctype: str, docname: str | int):
    _check_record(doctype, docname)
    return search.get_link_title(doctype, docname)


@frappe.whitelist()
def validate_link(doctype: str, docname: str, fields: list[str] | str | None = None):
    _check_record(doctype, docname)
    return client.validate_link(doctype, docname, fields)


@frappe.whitelist()
def search_global(text: str, start: int = 0, limit: int = 20, doctype: str = ""):
    from dinext_dms import file_access, scope_access

    if doctype == scope_access.FOLDER_ACCESS:
        return []
    results = _fallback(search_global, global_search.search)(text, start=start, limit=limit, doctype=doctype)
    # Search can index rows before their permissions are changed.
    names = {row["name"] for row in results if row["doctype"] == c.DOCUMENT}
    visible = set(frappe.get_list(c.DOCUMENT, filters=standalone_filters({"name": ("in", names)}),
                                  pluck="name", limit_page_length=0)) if names else set()
    files = {row["name"] for row in file_access.filter_attachment_rows(
        [row for row in results if row["doctype"] == "File"]
    )}
    return [
        row for row in results if row["doctype"] != scope_access.FOLDER_ACCESS
        and (row["doctype"] != c.DOCUMENT or row["name"] in visible)
        and (row["doctype"] != "File" or row["name"] in files)
    ]
