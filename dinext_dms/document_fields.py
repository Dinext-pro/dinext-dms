"""Apply the current Document metadata to a revision-scoped card."""

from datetime import date, time

import frappe
from frappe import _
from frappe.model import no_value_fields, table_fields
from frappe.utils import cint, strip_html

from dinext_dms import constants as c
from dinext_dms.access import document_allowed, document_role_permission, require_document, require_revision
from dinext_dms.identity import fingerprint

FIELD_RULES = "custom_dinext_field_rules"
FIELD_RULE = "Dinext DMS Category Field Rule"
ACCESS_FIELDS = {"only_me", "roles_with_access", "departments_with_access"}
SHARED_FIELDS = ACCESS_FIELDS | {"review_date", "expiry_date"}
READ_ONLY = {"category", "party_type", "party_name", "status", "current_version", "versions", "tags", "ocr_status", c.COMPANY}
INTERNAL_FIELDS = {
    c.OWNER_FIELD, c.WORKING, c.EFFECTIVE, c.TARGET_DOCTYPE, c.TARGET_NAME, c.TARGET_CREATION,
    c.TAGS_FIELD, c.MANAGEMENT_MODE, "is_deleted", "deleted_at", "deleted_by",
}
UNSUPPORTED_TYPES = {"Password", "Attach", "Attach Image"}
STANDALONE_DETAILS_FIELDS = {"party_type", "party_name", "tags"}


def supported_field(df):
    return (
        (df.fieldtype not in no_value_fields or df.fieldtype in table_fields)
        and df.fieldtype not in UNSUPPORTED_TYPES
        and df.fieldname not in INTERNAL_FIELDS and not df.is_virtual
    )


def _rules(category):
    if not category:
        return {}
    meta = frappe.get_meta(c.DOCUMENT)
    return {
        row.fieldname: row for row in frappe.get_cached_doc(c.CATEGORY, category).get(FIELD_RULES) or ()
        if meta.has_field(row.fieldname)
    }


def validate_category(category, method=None):
    fields = frappe.get_meta(c.DOCUMENT)
    seen = set()
    for row in category.get(FIELD_RULES) or ():
        df = fields.get_field(row.fieldname)
        if not df or not supported_field(df) or row.fieldname in seen:
            frappe.throw(_("Choose one rule per supported Document field."))
        if cint(row.required) and (not _visible(df, row) or df.read_only or row.fieldname in READ_ONLY):
            frappe.throw(_("A required field must be visible and editable."))
        seen.add(row.fieldname)


def _visible(df, rule=None):
    visibility = rule.get("visibility") if rule else None
    return visibility != "Hide" and (visibility == "Show" or not cint(df.hidden))


def _permissions(meta, right, parenttype=None, user=None):
    user = user or frappe.session.user
    if user == "Administrator":
        return {df.fieldname for df in meta.fields}
    permitted = set(meta.get_permitted_fieldnames(parenttype=parenttype, user=user, permission_type=right))
    levels = set(meta.get_permlevel_access(permission_type=right, parenttype=parenttype, user=user))
    if any(not df.permlevel and df.fieldname in permitted for df in meta.fields):
        levels.add(0)
    return permitted | {df.fieldname for df in meta.get_table_fields() if df.permlevel in levels}


def _manage_access(parent, user):
    return (
        (parent.owner == user or "System Manager" in frappe.get_roles(user) or user == "Administrator")
        and document_role_permission(user, "share", parent)
    )


def can_read_ocr(user=None):
    return "ocr_content" in _permissions(frappe.get_meta(c.DOCUMENT), "read", user=user)


def _fields(parent, rules, right, *, managed=True):
    permitted = _permissions(parent.meta, right)
    return {
        df.fieldname: df
        for df in parent.meta.fields
        if df.fieldname in permitted and supported_field(df)
        and (not managed and df.fieldname in STANDALONE_DETAILS_FIELDS or _visible(df, rules.get(df.fieldname)))
        and (right == "read" or (
            not df.read_only and not df.get("disabled") and (df.fieldname not in READ_ONLY or not managed)
            and (df.fieldname not in ACCESS_FIELDS or _manage_access(parent, frappe.session.user))
        ))
    }


def _table_value(df, value, *, right=None):
    if not isinstance(value, (list, tuple)) or len(value) > 500:
        frappe.throw(_("Invalid value for field {0}.").format(_(df.label)))
    meta = frappe.get_meta(df.options)
    permitted = _permissions(meta, right, c.DOCUMENT) if right else {field.fieldname for field in meta.fields}
    children = {
        child.fieldname: child for child in meta.fields
        if child.fieldname in permitted and supported_field(child) and child.fieldtype not in table_fields
        and (right != "read" or not child.hidden)
    }
    result = []
    for row in value:
        if not hasattr(row, "get"):
            frappe.throw(_("Invalid value for field {0}.").format(_(df.label)))
        selected = {key: row.get(key) for key in children if row.get(key) is not None}
        if right in ("write", "create"):
            for key in selected:
                if children[key].read_only or children[key].hidden:
                    frappe.throw(_("Field {0} cannot be edited.").format(_(children[key].label)), frappe.PermissionError)
        result.append(selected)
    return result


def _table_editable(df, right):
    if df.fieldtype not in table_fields:
        return True
    meta = frappe.get_meta(df.options)
    writable = _permissions(meta, right, c.DOCUMENT)
    return all(
        supported_field(child) and child.fieldname in writable and not child.read_only and not child.hidden
        for child in meta.fields if child.fieldtype not in no_value_fields or child.fieldtype in table_fields
    )


def _value(df, value, right=None):
    if df.fieldtype in table_fields:
        return _table_value(df, value or [], right=right)
    if isinstance(value, (date, time)):
        return str(value)
    if isinstance(value, (list, dict)) and df.fieldtype != "JSON":
        frappe.throw(_("Invalid value for field {0}.").format(_(df.label)))
    return value


def _shape(fields, rules, editable, values, *, stamp=None):
    return {
        "values": {key: _value(df, values.get(key), right="read") for key, df in fields.items()},
        "fields": list(fields),
        "editable": list(editable),
        "rules": {
            key: {"show": row.visibility == "Show", "required": bool(cint(row.required))}
            for key, row in rules.items() if key in fields
        },
        "stamp": stamp,
    }


def _revision_values(parent, revision, base):
    from dinext_dms.revisions import revision_text, snapshot_fields
    from dinext_dms.storage import version_content

    version = version_content(parent.name, revision.source_version_id)
    return {
        **base, **snapshot_fields(revision),
        "title": revision.title,
        "document_code": revision.document_number,
        "status": revision.workflow_state,
        "current_version": str(revision.revision_number),
        "party_type": parent.get(c.TARGET_DOCTYPE),
        "party_name": parent.get(c.TARGET_NAME),
        "ocr_status": version["ocr_status"],
        "ocr_content": revision_text(revision, version["text"]),
        "tags": [{"tag": row.tag} for row in parent.get(c.TAGS_FIELD) or ()],
    }


def stamp(parent, revision=None):
    return fingerprint([str(parent.modified), str(revision.modified) if revision else None])


def _can_start_working_revision(parent, revision):
    return parent.get(c.EFFECTIVE) == revision.name and not parent.get(c.WORKING)


def can_change_revision(parent, revision):
    return bool(
        not revision.sealed_at and not revision.docstatus and not revision.review_requested
        and revision.workflow_state == c.DRAFT and parent.get(c.WORKING) == revision.name
        or _can_start_working_revision(parent, revision)
    )


def managed_payload(parent, revision):
    user = frappe.session.user
    require_revision(revision, parent=parent)
    rules = _rules(parent.category)
    fields = _fields(parent, rules, "read")
    editable = {}
    if document_allowed(parent, user, "edit"):
        can_edit_revision = can_change_revision(parent, revision)
        editable = {
            key: df for key, df in _fields(parent, rules, "write").items()
            if key in fields and _table_editable(df, "write") and (key in SHARED_FIELDS or can_edit_revision)
        }
    values = _revision_values(parent, revision, {
        key: parent.get(key) for key in SHARED_FIELDS | READ_ONLY if key in fields
    })
    values["versions"] = []
    payload = _shape(fields, rules, editable, values, stamp=stamp(parent, revision))
    payload["new_revision_fields"] = (
        [key for key in editable if key not in SHARED_FIELDS] if _can_start_working_revision(parent, revision) else []
    )
    return payload


def standalone_payload(document, version_name=None):
    document.check_permission("read")
    fields = _fields(document, {}, "read", managed=False)
    editable = {}
    if document.has_permission("write"):
        editable = {
            key: df for key, df in _fields(document, {}, "write", managed=False).items()
            if key in fields and key not in {"versions", "ocr_status", "ocr_content", "current_version"}
            and _table_editable(df, "write")
        }
    values = document.as_dict()
    values["versions"] = []
    if version_name:
        version = next((row for row in document.versions if row.name == version_name), None)
        if not version:
            frappe.throw(_("Document is unavailable."), frappe.DoesNotExistError)
        values.update(ocr_content=version.ocr_content, ocr_status=version.ocr_status,
                      current_version=str(version.version_number))
    return _shape(fields, {}, editable, values, stamp=stamp(document))


def _normalized(parent, changes, editable, right):
    changes = frappe.parse_json(changes) if changes is not None else {}
    if not isinstance(changes, dict):
        frappe.throw(_("Invalid Document fields."))
    result = {}
    for key, value in changes.items():
        if key not in editable:
            frappe.throw(_("Field {0} cannot be edited.").format(frappe.bold(frappe.utils.escape_html(key))),
                         frappe.PermissionError)
        result[key] = _value(parent.meta.get_field(key), value, right=right)
    return result


def validate_values(parent, values, rules=None, *, changes=None):
    """Validate a proposed snapshot using standard Document field validators."""
    rules = _rules(parent.category) if rules is None else rules
    proposed = frappe.get_doc(parent.as_dict())
    proposed.update(values)
    for fieldname, rule in rules.items():
        if not cint(rule.required):
            continue
        value = proposed.get(fieldname)
        if value is None or value == [] or isinstance(value, str) and not strip_html(value).strip():
            frappe.throw(_("Field {0} is required for category {1}.").format(
                _(proposed.meta.get_label(fieldname)), frappe.bold(parent.category)), frappe.MandatoryError)
    _validate_conditions(proposed, values if changes is None else changes)
    proposed._validate_mandatory()
    proposed._action = "save"
    proposed._validate_links()
    for row in [proposed, *proposed.get_all_children()]:
        row._validate_data_fields()
        row._validate_selects()
        row._validate_non_negative()
        row._validate_length()
        row._sanitize_content()
    return proposed


def _validate_conditions(proposed, changes):
    # Frappe runs eval: and fn: expressions in the form. Plain field references
    # are also available on the server.
    for df in proposed.meta.fields:
        condition = df.read_only_depends_on
        if df.fieldname in changes and condition and proposed.meta.get_field(condition) and proposed.get(condition):
            frappe.throw(_("Field {0} cannot be edited.").format(_(df.label)), frappe.PermissionError)
        condition = df.mandatory_depends_on
        if condition and proposed.meta.get_field(condition) and proposed.get(condition):
            if proposed.get(df.fieldname) in (None, "", []):
                frappe.throw(_("Field {0} is required.").format(_(df.label)), frappe.MandatoryError)


def snapshot_values(proposed, fieldnames):
    return {
        key: _value(proposed.meta.get_field(key), proposed.get(key))
        for key in fieldnames if proposed.meta.has_field(key)
    }


def creation_payload(category=None, company=None, document=None, reuse_original=False):
    from dinext_dms.access import can_create_document, category_allowed, company_allowed, roles
    from dinext_dms.revisions import snapshot_fields

    user = frappe.session.user
    if document:
        parent = frappe.get_doc(c.DOCUMENT, document)
        require_document(parent, "edit")
        right = "write"
        source = parent.get(c.EFFECTIVE)
        previous = snapshot_fields(frappe.get_doc(c.REVISION, source)) if source else {}
        if not cint(reuse_original):
            previous.pop("ocr_content", None)
    else:
        if not (can_create_document(user) and category_allowed(category, user, roles(user)) and company_allowed(company, user)):
            frappe.throw(_("You do not have access to this document."), frappe.PermissionError)
        parent = frappe.new_doc(c.DOCUMENT)
        parent.category = category
        parent.set(c.COMPANY, company)
        right, previous = "create", {}
    rules = _rules(parent.category)
    fields = _fields(parent, rules, "read")
    editable = _creation_fields(parent, rules, right=right)
    values = {**parent.as_dict(), **previous}
    if document and not cint(reuse_original):
        values["ocr_content"] = None
    payload = _shape(fields, rules, editable, values)
    payload["required"] = [
        key for key, df in editable.items()
        if df.reqd or cint(rules.get(key, {}).get("required"))
    ]
    return payload


def _creation_fields(parent, rules, *, right="create"):
    return {
        key: df for key, df in _fields(parent, rules, right).items()
        if key not in {"title", "document_code"} and key not in ACCESS_FIELDS and _table_editable(df, right)
    }


def prepare_ingest(parent, title, number, field_values, *, carry_ocr=False):
    from dinext_dms.revisions import snapshot_fields

    rules = _rules(parent.category)
    source = parent.get(c.EFFECTIVE)
    carried = snapshot_fields(frappe.get_doc(c.REVISION, source)) if source else {}
    # A new original gets its own OCR. Edits that reuse an original can explicitly
    # carry the correction when the previous text is relevant.
    if not carry_ocr:
        carried.pop("ocr_content", None)
    right = "create" if parent.is_new() else "write"
    permitted = _permissions(parent.meta, right)
    for key, value in (("title", title), ("document_code", number)):
        df = parent.meta.get_field(key)
        if value and (parent.is_new() or value != parent.get(key)) and (
            key not in permitted or df.read_only or df.get("disabled")
        ):
            frappe.throw(_("Field {0} cannot be edited.").format(_(df.label)), frappe.PermissionError)
    fields = _creation_fields(parent, rules) if parent.is_new() else {
        key: df for key, df in _fields(parent, rules, right).items()
        if key not in ACCESS_FIELDS and _table_editable(df, right)
    }
    entered = _normalized(parent, field_values, fields, right)
    extras = {
        key: value for key, value in {**carried, **entered}.items()
        if parent.meta.has_field(key) and key not in SHARED_FIELDS | READ_ONLY | {"title", "document_code"}
    }
    dates = {key: value for key, value in entered.items() if key in {"expiry_date", "review_date"}}
    if dates:
        from dinext_dms.lifecycle import document_dates

        document_dates(dates.get("expiry_date", parent.expiry_date), dates.get("review_date", parent.review_date))
    proposed = validate_values(parent, {**extras, **dates, "title": title, "document_code": number}, rules, changes=entered)
    if parent.is_new():
        parent.update(snapshot_values(proposed, extras.keys() | dates.keys()))
    elif dates:
        frappe.db.set_value(c.DOCUMENT, parent.name, snapshot_values(proposed, dates))
    return snapshot_values(proposed, extras)


def edit_managed(document, revision_name, changes, expected, *, operation_id, legacy=False):
    from document_management.frappe_document_management.utils.document_provider import provider_write
    from dinext_dms.ingestion import _plain_text, ingest
    from dinext_dms.revisions import allow_revision_write, read_original, write_snapshot, snapshot_fields
    from dinext_dms.lifecycle import document_dates

    frappe.db.get_value("User", frappe.session.user, "name", for_update=True)
    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    require_document(parent, "edit")
    revision = frappe.get_doc(c.REVISION, revision_name, for_update=True)
    payload = managed_payload(parent, revision)
    if expected != payload["stamp"]:
        frappe.throw(_("The document changed. Reopen it before saving."), frappe.TimestampMismatchError)

    editable = payload["editable"]
    if legacy and parent.get(c.EFFECTIVE) == revision.name and parent.get(c.WORKING):
        # Legacy Quick Edit may replay a successful load. Ingestion matches the request
        # fingerprint and refuses another working revision when the key is new.
        rules = _rules(parent.category)
        allowed = _fields(parent, rules, "write")
        editable = {*editable, *({"title", "document_code"} & allowed.keys() & set(payload["fields"]))}
    changes = _normalized(parent, changes, editable, "write")
    dates = {key: changes[key] for key in ("expiry_date", "review_date") if key in changes}
    if dates:
        document_dates(dates.get("expiry_date", parent.expiry_date), dates.get("review_date", parent.review_date))
    title = _plain_text(changes.get("title", revision.title), "Title", required=True)
    number = _plain_text(changes.get("document_code", revision.document_number), "Document Number")
    old_values = snapshot_fields(revision)
    revised = {key: value for key, value in changes.items() if key not in SHARED_FIELDS | {"title", "document_code"}}
    shared = {key: value for key, value in changes.items() if key in SHARED_FIELDS}
    proposed = validate_values(
        parent, {**old_values, **revised, **shared, "title": title, "document_code": number}, changes=changes,
    )
    metadata = snapshot_values(proposed, old_values.keys() | revised.keys())
    if revised or title != revision.title or number != (revision.document_number or ""):
        if parent.get(c.WORKING) == revision.name and can_change_revision(parent, revision):
            revision.title, revision.document_number = title, number
            write_snapshot(parent, revision, metadata)
            with allow_revision_write(edit_draft=True):
                revision.save(ignore_permissions=True)
        else:
            filename, body = read_original(revision)
            revision = ingest(
                filename=filename, content=body, operation_id=operation_id, title=title, document_number=number,
                document=parent.name, field_values=revised, carry_ocr=True,
            )
            parent.reload()
    if shared:
        parent.update(snapshot_values(proposed, shared))
        parent.flags.ignore_mandatory = True  # The projection with revision values passed the standard check.
        with provider_write(c.PROVIDER):
            parent.save(ignore_permissions=True)
    return {"document": parent.name, "revision": revision.name}


def edit_standalone(document, changes, expected):
    payload = standalone_payload(document)
    document.check_permission("write")
    if expected != payload["stamp"]:
        frappe.throw(_("The document changed. Reopen it before saving."), frappe.TimestampMismatchError)
    document.update(_normalized(document, changes, payload["editable"], "write"))
    document.save()
    return {"document": document.name}
