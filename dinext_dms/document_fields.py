"""Apply the current Document metadata to a revision-scoped card."""

from datetime import date, time

import frappe
from frappe import _
from frappe.model import no_value_fields, table_fields
from frappe.model.naming import set_new_name
from frappe.utils import cint, strip_html

from dinext_dms import constants as c
from dinext_dms.access import document_allowed, document_role_permission, require_document, require_revision
from dinext_dms.identity import fingerprint

FIELD_RULES = "custom_dinext_field_rules"
FIELD_RULE = "Dinext DMS Category Field Rule"
FIELD_VERSION_RULES = "custom_dinext_field_version_rules"
FIELD_VERSION_RULE = "Dinext DMS Field Version Rule"
DEFAULT_FIELD_VERSION_RULE = "*"
NEW_REVISION = "New Revision"
CURRENT_REVISION = "Current Revision"
ACCESS_FIELDS = {"only_me", "roles_with_access", "departments_with_access"}
SHARED_FIELDS = ACCESS_FIELDS | {"review_date", "expiry_date"}
REVISION_IDENTITY_FIELDS = {"title", "document_code"}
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


def _workflow_state_fields():
    return {"workflow_state"} | set(frappe.get_all(
        "Workflow", filters={"document_type": c.DOCUMENT}, pluck="workflow_state_field",
    ))


def _version_choice_fields():
    excluded = SHARED_FIELDS | READ_ONLY | REVISION_IDENTITY_FIELDS | {c.EFFECTIVE_DATE} | c.APPROVAL_FIELDS | _workflow_state_fields()
    return {
        df.fieldname for df in frappe.get_meta(c.DOCUMENT).fields
        if supported_field(df) and not df.read_only and not df.get("disabled")
        and df.fieldname not in excluded
    }


@frappe.whitelist(methods=["GET"])
def get_field_version_choices():
    frappe.has_permission(c.SETTINGS, "read", throw=True)
    return [DEFAULT_FIELD_VERSION_RULE, *sorted(_version_choice_fields())]


def validate_version_settings(settings, method=None):
    if not settings.meta.has_field(FIELD_VERSION_RULES):
        return
    rows = settings.get(FIELD_VERSION_RULES) or ()
    choices = _version_choice_fields() | {DEFAULT_FIELD_VERSION_RULE}
    seen = set()
    for row in rows:
        if row.fieldname not in choices or row.fieldname in seen:
            frappe.throw(_("Choose one versioning rule per supported Document field."))
        if row.mode not in {NEW_REVISION, CURRENT_REVISION}:
            frappe.throw(_("Choose a valid versioning mode."))
        seen.add(row.fieldname)
    if DEFAULT_FIELD_VERSION_RULE not in seen:
        frappe.throw(_("Set a versioning rule for all other fields."))


def _current_revision_fields(*, lock=False):
    settings = frappe.get_doc(c.SETTINGS, c.SETTINGS, for_update=lock)
    rules = {row.fieldname: row.mode for row in settings.get(FIELD_VERSION_RULES) or ()}
    default_mode = rules.get(DEFAULT_FIELD_VERSION_RULE)
    if default_mode not in {NEW_REVISION, CURRENT_REVISION}:
        frappe.throw(_("Set a versioning rule for all other fields."))
    return {field for field in _version_choice_fields() if rules.get(field, default_mode) == CURRENT_REVISION}


def _rules(category):
    if not category:
        return {}
    from dinext_dms.approver_selection import enabled

    meta = frappe.get_meta(c.DOCUMENT)
    rules = {
        row.fieldname: row for row in frappe.get_cached_doc(c.CATEGORY, category).get(FIELD_RULES) or ()
        if meta.has_field(row.fieldname)
    }
    if c.APPROVAL_FIELDS.intersection(rules) and not enabled(category):
        for field in c.APPROVAL_FIELDS:
            rules.pop(field, None)
    return rules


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
    from dinext_dms.approver_selection import enabled

    permitted = _permissions(parent.meta, right)
    if c.APPROVAL_FIELDS & permitted and (not managed or not enabled(parent.category)):
        permitted -= c.APPROVAL_FIELDS
    if right != "read":
        permitted -= _workflow_state_fields()
    return {
        df.fieldname: df
        for df in parent.meta.fields
        if df.fieldname in permitted and supported_field(df)
        and (managed or df.fieldname != c.EFFECTIVE_DATE)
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
    from dinext_dms.revisions import display_state, revision_fields, revision_text
    from dinext_dms.storage import version_content

    version = version_content(parent.name, revision.source_version_id)
    return {
        **base, **revision_fields(revision),
        "title": revision.title,
        "document_code": revision.document_number,
        "status": display_state(revision),
        "current_version": str(revision.revision_number),
        "party_type": parent.get(c.TARGET_DOCTYPE),
        "party_name": parent.get(c.TARGET_NAME),
        "ocr_status": version["ocr_status"],
        "ocr_content": revision_text(revision, version["text"]),
        "tags": [{"tag": row.tag} for row in parent.get(c.TAGS_FIELD) or ()],
    }


def stamp(parent, revision=None, *, current_fields=None):
    if not revision:
        return fingerprint([str(parent.modified), None])
    if current_fields is None:
        current_fields = _current_revision_fields()
    return fingerprint([str(parent.modified), str(revision.modified), sorted(current_fields)])


def _can_start_working_revision(parent, revision):
    from dinext_dms.revisions import can_edit_current_fields

    return can_edit_current_fields(parent, revision) and not parent.get(c.WORKING)


def _withdrawn(revision):
    publication = revision.get("publication_status")
    outcome = revision.get("approval_outcome")
    if publication or outcome:
        return c.WITHDRAWN in (publication, outcome)
    return not revision.review_requested and revision.workflow_state == c.WITHDRAWN


def can_change_revision(parent, revision):
    return bool(
        not revision.sealed_at and not revision.docstatus and not revision.review_requested
        and revision.workflow_state == c.DRAFT and parent.get(c.WORKING) == revision.name
        or _can_start_working_revision(parent, revision)
    )


def managed_payload(parent, revision, *, current_fields=None):
    from dinext_dms.revisions import can_edit_current_fields

    user = frappe.session.user
    require_revision(revision, parent=parent)
    rules = _rules(parent.category)
    fields = _fields(parent, rules, "read")
    if current_fields is None:
        current_fields = _current_revision_fields()
    editable = {}
    if not _withdrawn(revision) and revision.docstatus != 2 and document_allowed(parent, user, "edit"):
        edit_revision = can_change_revision(parent, revision)
        edit_current = can_edit_current_fields(parent, revision)
        editable = {
            key: df for key, df in _fields(parent, rules, "write").items()
            if key in fields and _table_editable(df, "write")
            and (key not in c.APPROVAL_FIELDS or not revision.sealed_at)
            and (edit_revision or key in SHARED_FIELDS or edit_current and key in current_fields)
        }
    values = _revision_values(parent, revision, {
        key: parent.get(key) for key in SHARED_FIELDS | READ_ONLY if key in fields
    })
    values["versions"] = []
    payload = _shape(fields, rules, editable, values, stamp=stamp(parent, revision, current_fields=current_fields))
    payload["provider"] = c.PROVIDER
    payload["new_revision_fields"] = (
        [key for key in editable if key not in SHARED_FIELDS | current_fields]
        if _can_start_working_revision(parent, revision) else []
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


def _unchanged(value, previous):
    return value == previous or (value in (None, "") and previous in (None, ""))


def _normalized(parent, changes, editable, right):
    changes = frappe.parse_json(changes) if changes is not None else {}
    if not isinstance(changes, dict):
        frappe.throw(_("Invalid Document fields."))
    result = {}
    for key, value in changes.items():
        if key not in editable:
            frappe.throw(_("Field {0} cannot be edited.").format(frappe.bold(frappe.utils.escape_html(key))),
                         frappe.PermissionError)
        if key == c.EFFECTIVE_DATE:
            from dinext_dms.release import effective_date

            value = effective_date(value)
        result[key] = _value(parent.meta.get_field(key), value, right=right)
    if c.APPROVAL_FIELDS.intersection(result):
        from dinext_dms.approver_selection import check_links

        check_links(result)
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
    changed = values if changes is None else changes
    _validate_conditions(proposed, changed)
    proposed._validate_mandatory()
    proposed._action = "save"
    # Choices in the previous snapshot can refer to a group that has since been deleted.
    carried = {
        field: proposed.get(field) for field in c.APPROVAL_FIELDS - changed.keys() if proposed.get(field)
    }
    for field in carried:
        proposed.set(field, [])
    proposed._validate_links()
    for field, rows in carried.items():
        proposed.set(field, rows)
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


def _carried_fields(parent, *, reuse_effective=False, reuse_revision=None, original_sha256=None):
    from dinext_dms.revisions import revision_fields

    lock = original_sha256 is not None
    effective = parent.get(c.EFFECTIVE)
    released = frappe.get_doc(c.REVISION, effective, for_update=lock) if effective else None
    previous = revision_fields(released) if released else {}
    previous.pop(c.EFFECTIVE_DATE, None)
    if not parent.is_new():
        latest = frappe.db.get_value(c.REVISION, {"document": parent.name}, ["name", "metadata_snapshot"],
                                     as_dict=True, order_by="revision_number desc", for_update=lock)
        if latest and (not released or latest.name != released.name):
            from dinext_dms.revisions import snapshot_fields

            choices = snapshot_fields(latest)
            for field in c.APPROVAL_FIELDS:
                previous.pop(field, None)
                if field in choices:
                    previous[field] = choices[field]
    ocr_source = released if reuse_effective else None
    if reuse_revision:
        ocr_source = (
            released if reuse_revision == effective else frappe.get_doc(c.REVISION, reuse_revision, for_update=lock)
        )
        require_revision(ocr_source, parent=parent)
    if ocr_source and lock and ocr_source.original_sha256 != original_sha256:
        if reuse_revision:
            frappe.throw(_("The original does not match this revision."))
        ocr_source = None

    if ocr_source is not released:
        previous.pop("ocr_content", None)
        selected = revision_fields(ocr_source) if ocr_source else {}
        if "ocr_content" in selected:
            previous["ocr_content"] = selected["ocr_content"]
    return previous


def creation_payload(category=None, company=None, document=None, reuse_original=False, reuse_revision=None):
    from dinext_dms.access import can_create_document, category_allowed, company_allowed, roles

    user = frappe.session.user
    if document:
        parent = frappe.get_doc(c.DOCUMENT, document)
        require_document(parent, "edit")
        right = "write"
        previous = _carried_fields(parent, reuse_effective=bool(cint(reuse_original)), reuse_revision=reuse_revision)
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
    values = {**parent.as_dict(), **previous, c.EFFECTIVE_DATE: None}
    if document and "ocr_content" not in previous:
        values["ocr_content"] = None
    payload = _shape(fields, rules, editable, values)
    payload["provider"] = c.PROVIDER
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


def prepare_ingest(parent, title, number, field_values, *, original_sha256, carry_ocr=False, ocr_source_revision=None):
    rules = _rules(parent.category)
    carried = _carried_fields(
        parent, reuse_effective=carry_ocr, reuse_revision=ocr_source_revision, original_sha256=original_sha256,
    )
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
    if parent.is_new() and not number:
        parent.update({**extras, **dates})
        set_new_name(parent)
        number = parent.document_code = parent.name
    proposed = validate_values(parent, {**extras, **dates, "title": title, "document_code": number}, rules, changes=entered)
    if parent.is_new():
        parent.update(snapshot_values(proposed, extras.keys() | dates.keys()))
        parent.set(c.EFFECTIVE_DATE, None)
        for name in c.APPROVAL_FIELDS:
            parent.set(name, [])
    elif dates:
        frappe.db.set_value(c.DOCUMENT, parent.name, snapshot_values(proposed, dates))
    return number, snapshot_values(proposed, extras)


def edit_managed(document, revision_name, changes, expected, *, operation_id, legacy=False):
    from document_management.frappe_document_management.utils.document_provider import provider_write
    from dinext_dms.ingestion import _plain_text, ingest
    from dinext_dms.revisions import allow_revision_write, read_original, revision_fields, save_current_fields, write_snapshot
    from dinext_dms.lifecycle import document_dates

    frappe.db.get_value("User", frappe.session.user, "name", for_update=True)
    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    require_document(parent, "edit")
    revision = frappe.get_doc(c.REVISION, revision_name, for_update=True)
    current_fields = _current_revision_fields(lock=True)
    payload = managed_payload(parent, revision, current_fields=current_fields)
    if _withdrawn(revision) or revision.docstatus == 2:
        frappe.throw(_("This revision cannot be edited."), frappe.PermissionError)
    if expected != payload["stamp"]:
        frappe.throw(_("The document changed. Reopen it before saving."), frappe.TimestampMismatchError)

    editable = payload["editable"]
    if legacy and parent.get(c.EFFECTIVE) == revision.name and parent.get(c.WORKING):
        # Legacy Quick Edit may replay a successful load. Ingestion matches the request
        # fingerprint and refuses another working revision when the key is new.
        rules = _rules(parent.category)
        allowed = _fields(parent, rules, "write")
        editable = {*editable, *({"title", "document_code"} & allowed.keys() & set(payload["fields"]))}
    changes = {
        key: value for key, value in _normalized(parent, changes, editable, "write").items()
        if not _unchanged(value, payload["values"].get(key))
    }
    dates = {key: changes[key] for key in ("expiry_date", "review_date") if key in changes}
    if dates:
        document_dates(dates.get("expiry_date", parent.expiry_date), dates.get("review_date", parent.review_date))
    title = _plain_text(changes["title"], "Title", required=True) if "title" in changes else revision.title
    number = (
        _plain_text(changes["document_code"], "Document Number")
        if "document_code" in changes else revision.document_number or ""
    )
    old_values = revision_fields(revision)
    revised = {key: value for key, value in changes.items() if key not in SHARED_FIELDS | REVISION_IDENTITY_FIELDS}
    shared = {key: value for key, value in changes.items() if key in SHARED_FIELDS}
    proposed = validate_values(
        parent, {**old_values, **revised, **shared, "title": title, "document_code": number}, changes=changes,
    )
    identity_changed = title != revision.title or number != (revision.document_number or "")
    if parent.get(c.WORKING) == revision.name and can_change_revision(parent, revision):
        if revised or identity_changed:
            revision.title, revision.document_number = title, number
            write_snapshot(parent, revision, snapshot_values(proposed, old_values.keys() | revised.keys()))
        if revised or identity_changed or c.APPROVAL_FIELDS.intersection(old_values):
            with allow_revision_write(mode="draft"):
                revision.save(ignore_permissions=True)
    elif identity_changed or revised.keys() - current_fields:
        filename, body = read_original(revision)
        revision = ingest(
            filename=filename, content=body, operation_id=operation_id, title=title, document_number=number,
            document=parent.name, field_values=revised, carry_ocr=True,
        )
        parent.reload()
    elif revised:
        save_current_fields(parent, revision, snapshot_values(proposed, revised))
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
