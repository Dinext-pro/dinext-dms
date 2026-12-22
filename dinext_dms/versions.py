"""Keep managed file versions in a private table on the native Document."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlencode

import frappe
from frappe import _

from dinext_dms import constants as c

_insert_allowed = ContextVar("dinext_managed_version_insert", default=False)
_READ_FIELDS = {
    "document": "parent",
    "file_name": c.VERSION_FILE_NAME,
    "file_checksum": c.VERSION_SHA256,
    "original_id": "attachment",
}


def version_filters(document=None, **filters):
    if document is not None:
        filters["parent"] = document
    return {**filters, "parenttype": c.DOCUMENT, "parentfield": c.VERSIONS_FIELD}


def version_fields(*names):
    return [f"{_READ_FIELDS[name]} as {name}" if name in _READ_FIELDS else name for name in names]


def attachment_url(version_name, representation):
    query = urlencode({"source_version_id": version_name, "representation": representation})
    return f"/api/method/dinext_dms.api.read_revision?{query}"


def configure_fields():
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    # The native file_checksum is unique across standalone documents. Managed
    # documents each retain their own private file, even for identical bytes.
    technical = {"hidden": 1, "read_only": 1, "no_copy": 1}
    create_custom_fields({
        c.DOCUMENT: [{
            "fieldname": c.VERSIONS_FIELD, "label": "Managed File Versions", "fieldtype": "Table",
            "options": c.VERSION, "insert_after": "versions", "permlevel": 99, **technical,
        }],
        c.VERSION: [
            {
                "fieldname": c.VERSION_FILE_NAME, "label": "Managed File Name", "fieldtype": "Small Text",
                "insert_after": "attachment", **technical,
            },
            {
                "fieldname": c.VERSION_SHA256, "label": "Managed File SHA-256", "fieldtype": "Data",
                "insert_after": "file_checksum", "search_index": 1, **technical,
            },
        ],
    }, update=True)


def _protected(row):
    return row.get("parenttype") == c.DOCUMENT and row.get("parentfield") == c.VERSIONS_FIELD


def is_managed_version(name):
    return bool(name and frappe.db.exists(c.VERSION, version_filters(name=name)))


def deny_native_version():
    frappe.throw(_("Document version is unavailable."), frappe.PermissionError)


def guard_native_version_request(request=None):
    # The administrative REST copy route can serialize a child with its
    # parent fields removed. Check the route before it loads the record.
    path = (request or frappe.request).path
    for prefix in ("/api/resource/", "/api/v1/resource/", "/api/v2/document/"):
        if path.startswith(prefix):
            doctype, _, tail = path.removeprefix(prefix).partition("/")
            name = tail.partition("/")[0]
            if doctype == c.VERSION and is_managed_version(name):
                deny_native_version()
            return


@contextmanager
def allow_version_insert():
    token = _insert_allowed.set(True)
    try:
        yield
    finally:
        _insert_allowed.reset(token)


def guard_version_write(doc, method=None, *args):
    if _insert_allowed.get() and doc.is_new() and _protected(doc) and method == "validate":
        return
    if _protected(doc) or is_managed_version(doc.name):
        deny_native_version()


def guard_document_versions(doc, method=None):
    previous = doc.get_doc_before_save()
    current = doc.get(c.VERSIONS_FIELD) or []
    saved = (previous.get(c.VERSIONS_FIELD) or []) if previous else []
    if current or saved:
        if doc.get(c.OWNER_FIELD) != c.PROVIDER or [row.name for row in current] != [row.name for row in saved]:
            deny_native_version()
        # Parent saves can follow a processing update. Retain the locked rows
        # from before this save, including their current OCR and preview state.
        doc.set(c.VERSIONS_FIELD, saved)
    if names := [row.name for row in doc.get("versions") or [] if row.name]:
        if frappe.db.exists(c.VERSION, version_filters(name=("in", names))):
            deny_native_version()


def version_permission(doc=None, ptype="read", user=None, **kwargs):
    if doc and (_protected(doc) or is_managed_version(doc.name)):
        return False
    return None


def version_query(user=None, doctype=None):
    table = frappe.qb.DocType(c.VERSION)
    outside_managed_table = (
        (table.parenttype != c.DOCUMENT) | table.parenttype.isnull()
        | (table.parentfield != c.VERSIONS_FIELD) | table.parentfield.isnull()
    )
    return "(" + outside_managed_table.get_sql(with_namespace=True, quote_char="`") + ")"


def _redact(value):
    if isinstance(value, dict):
        if c.VERSIONS_FIELD in value:
            del value[c.VERSIONS_FIELD]
            changed = True
        else:
            changed = False
        for key, item in list(value.items()):
            if isinstance(item, dict) and _protected(item):
                del value[key]
                changed = True
            else:
                changed = _redact(item) or changed
        return changed
    if isinstance(value, list):
        count = len(value)
        value[:] = [item for item in value if not isinstance(item, dict) or not _protected(item)]
        changed = len(value) != count
        for item in value:
            changed = _redact(item) or changed
        return changed
    return False


def redact_version_response(request, response):
    # Frappe grants Administrator access to direct child reads before permlevels.
    if response.mimetype != "application/json" or response.is_streamed or response.direct_passthrough:
        return
    raw = response.get_data()
    if c.VERSIONS_FIELD.encode() not in raw:
        return
    try:
        payload = json.loads(raw)
    except ValueError:
        return
    if isinstance(payload, dict) and _protected(payload):
        response.status_code = 403
        response.set_data(json.dumps({"exc_type": "PermissionError"}))
    elif isinstance(payload, dict) and any(
        isinstance(payload.get(key), dict) and _protected(payload[key]) for key in ("message", "data")
    ):
        response.status_code = 403
        response.set_data(json.dumps({"exc_type": "PermissionError"}))
    elif _redact(payload):
        response.set_data(json.dumps(payload, ensure_ascii=False))
