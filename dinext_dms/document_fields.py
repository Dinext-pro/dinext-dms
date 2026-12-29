"""Apply the current Document metadata to a revision-scoped card."""

from contextvars import ContextVar
from datetime import date, time

import frappe
from frappe import _
from frappe.custom.doctype.customize_form.customize_form import CustomizeForm
from frappe.model import no_value_fields, table_fields
from frappe.model.base_document import BaseDocument
from frappe.model.naming import set_new_name
from frappe.utils import cint, strip_html

from dinext_dms import authors, constants as c, revision_tags
from dinext_dms.access import (
    document_allowed, document_role_permission, require_document, require_revision, visible_primary_context,
)
from dinext_dms.identity import fingerprint
from dinext_dms.models import CreationFieldsResponse, EditDocumentResponse, FieldProjection, RevisionFieldProjection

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
    c.VERSIONS_FIELD, c.MANAGEMENT_MODE, "is_deleted", "deleted_at", "deleted_by",
}
UNSUPPORTED_TYPES = {"Password", "Attach", "Attach Image"}
STANDALONE_DETAILS_FIELDS = {"party_type", "party_name", "tags"}
SERVER_DEPENDENCIES = ("mandatory_depends_on", "read_only_depends_on")
_CUSTOMIZING_METADATA = ContextVar("dinext_dms_customizing_metadata", default=None)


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
        if (supported_field(df) or df.fieldname in c.WORKFLOW_REQUEST_FIELDS)
        and not df.read_only and not df.get("disabled") and df.fieldname not in excluded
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


def validate_field_metadata(doc, method=None):
    """Check server-backed dependencies when editing Document metadata."""
    from dinext_dms.document_field_conditions import validate_dependency

    metadata_type = doc.doctype
    if metadata_type == "Property Setter":
        if (
            doc.doctype_or_field != "DocField" or doc.property not in SERVER_DEPENDENCIES
            or not doc.field_name or not doc.value
        ):
            return
        doctype = doc.doc_type
    elif metadata_type == "Custom Field":
        doctype = doc.dt
    elif metadata_type == "Customize Form":
        doctype = doc.doc_type
    else:
        doctype = doc.name
    if not doctype or doctype == _CUSTOMIZING_METADATA.get():
        return

    parent = frappe.get_meta(c.DOCUMENT)
    if doctype != c.DOCUMENT and not any(df.options == doctype and supported_field(df) for df in parent.get_table_fields()):
        return
    meta = parent if doctype == c.DOCUMENT else frappe.get_meta(doctype)
    scope_fields = {df.fieldname for df in meta.fields}
    previous = {df.fieldname: df for df in meta.fields}

    if metadata_type == "Custom Field":
        candidates = [doc]
        scope_fields.add(doc.fieldname)
        previous = {doc.fieldname: doc.get_doc_before_save()}
    elif metadata_type == "Property Setter":
        field = meta.get_field(doc.field_name)
        if not field or not supported_field(field):
            return
        parent_fields = scope_fields if doctype == c.DOCUMENT else {df.fieldname for df in parent.fields}
        validate_dependency(doc.value, scope_fields, parent_fields, field)
        return
    else:
        candidates = doc.fields
        if metadata_type == "Customize Form":
            scope_fields = {df.fieldname for df in candidates}
        else:
            scope_fields.update(df.fieldname for df in candidates)

    parent_fields = scope_fields if doctype == c.DOCUMENT else {df.fieldname for df in parent.fields}
    for df in candidates:
        if not supported_field(df):
            continue
        before = previous.get(df.fieldname)
        for condition in SERVER_DEPENDENCIES:
            expression = df.get(condition)
            if expression and (not before or expression != before.get(condition)):
                validate_dependency(expression, scope_fields, parent_fields, df)


class DinextCustomizeForm(CustomizeForm):
    @frappe.whitelist()
    def save_customization(self):
        # Frappe writes existing Custom Fields directly from Customize Form.
        # Check the complete proposed schema before individual writes or schema changes.
        validate_field_metadata(self)
        token = _CUSTOMIZING_METADATA.set(self.doc_type)
        try:
            return super().save_customization()
        finally:
            _CUSTOMIZING_METADATA.reset(token)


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


def can_read_author(user=None):
    meta = frappe.get_meta(c.DOCUMENT)
    field = meta.get_field(c.REVISION_AUTHOR)
    return bool(field and not field.hidden and field.fieldname in _permissions(meta, "read", user=user))


def _fields(parent, rules, right, *, managed=True, include_requests=False):
    from dinext_dms.approver_selection import enabled

    permitted = _permissions(parent.meta, right)
    if c.APPROVAL_FIELDS & permitted and (not managed or not enabled(parent.category)):
        permitted -= c.APPROVAL_FIELDS
    if right != "read":
        permitted -= _workflow_state_fields()
    return {
        df.fieldname: df
        for df in parent.meta.fields
        if df.fieldname in permitted
        and (
            supported_field(df)
            or right == "read" and df.fieldname == c.REVISION_AUTHOR
            or include_requests and df.fieldname in c.WORKFLOW_REQUEST_FIELDS
        )
        and (managed or df.fieldname != c.EFFECTIVE_DATE)
        and (not managed and df.fieldname in STANDALONE_DETAILS_FIELDS or _visible(df, rules.get(df.fieldname)))
        and (right == "read" or (
            not df.read_only and df.fieldtype != "Read Only" and not df.get("disabled")
            and (df.fieldname not in READ_ONLY or not managed)
            and (df.fieldname not in ACCESS_FIELDS or _manage_access(parent, frappe.session.user))
        ))
    }


def _columns(df, right=None):
    meta = frappe.get_meta(df.options)
    permitted = _permissions(meta, right, c.DOCUMENT) if right else None
    return {
        child.fieldname: child for child in meta.fields
        if supported_field(child) and child.fieldtype not in table_fields
        and (permitted is None or child.fieldname in permitted and not child.hidden)
        and (right not in ("create", "write") or not (
            child.read_only or child.get("disabled") or child.fieldtype == "Read Only"
            or child.fetch_from and not child.fetch_if_empty
        ))
    }


def _row_id(row, index):
    # Old revision snapshots contained only cells. This token is scoped to the locked
    # revision and field, and is carried into the edited snapshot, including on reorder.
    return row.get("_row_id") or row.get("name") or f"legacy-{index + 1}"


def _table_rows(df, value):
    if not isinstance(value, (list, tuple)) or len(value) > 500 or any(not hasattr(row, "get") for row in value):
        frappe.throw(_("Invalid value for field {0}.").format(_(df.label)))
    return value


def _row_cells(row, columns):
    stored = row if isinstance(row, dict) else vars(row)
    return {key: _value(child, row.get(key)) for key, child in columns.items() if key in stored}


def _table_value(df, value, *, right=None):
    columns = _columns(df, right)
    result = []
    for index, row in enumerate(_table_rows(df, value)):
        cells = _row_cells(row, columns)
        if df.fieldtype == "Table":
            cells["_row_id"] = _row_id(row, index)
        result.append(cells)
    return result


def _table_editable(df, right):
    return df.fieldtype not in table_fields or bool(_columns(df, right).keys() & _columns(df, "read").keys())


def _merge_table(parent, df, rows, previous, right, *, importing):
    columns = _columns(df)
    readable = _columns(df, "read")
    writable = _columns(df, right).keys() & readable.keys()
    link = next((field.fieldname for field in columns.values() if field.fieldtype == "Link"), None)
    multiselect = df.fieldtype == "Table MultiSelect"
    existing = {(row.get(link) if multiselect else _row_id(row, i)): row for i, row in enumerate(previous or [])}
    seen = set()
    result = []
    for row in _table_rows(df, rows):
        if not isinstance(row, dict):
            frappe.throw(_("Invalid value for field {0}.").format(_(df.label)))
        key = row.get(link) if multiselect else row.get("_row_id")
        if key is not None and (not isinstance(key, str) or key in seen
                                or not multiselect and key not in existing and not importing):
            frappe.throw(_("Invalid row in field {0}. Reopen the document.").format(_(df.label)))
        if key is not None:
            seen.add(key)
        source = existing.get(key)
        if source is None:
            source = frappe.new_doc(df.options, parent_doc=parent, parentfield=df.fieldname)
        cells = _row_cells(source, columns)
        for name, value in row.items():
            if name == "_row_id":
                continue
            if name not in writable:
                if importing and name in columns:
                    continue  # Only destination values may supply protected cells.
                if name in readable and _unchanged(value, cells.get(name)):
                    continue
                frappe.throw(_("Field {0} cannot be edited.").format(frappe.utils.escape_html(name)),
                             frappe.PermissionError)
            cells[name] = _value(columns[name], value)
        if df.fieldtype == "Table":
            cells["_row_id"] = key if key in existing else frappe.generate_hash(length=20)
        if key in existing and isinstance(source, BaseDocument):
            # Native saves must retain both the primary key and unsupported storage fields.
            cells = {**source.as_dict(), **cells}
        result.append(cells)
    return result


def _value(df, value, right=None):
    if df.fieldtype in table_fields:
        return _table_value(df, value or [], right=right)
    if isinstance(value, (date, time)):
        return str(value)
    if isinstance(value, (list, dict)) and df.fieldtype != "JSON":
        frappe.throw(_("Invalid value for field {0}.").format(_(df.label)))
    return value


def _shape(fields, rules, editable, values, *, stamp=None, right="write") -> FieldProjection:
    from dinext_dms.folders import FolderTree, readable_folder

    visible = {key: _value(df, values.get(key), right="read") for key, df in fields.items()}
    if folder := visible.get("folder"):
        if not readable_folder(folder):
            visible["folder"] = None
        else:
            tree = FolderTree()
            if folder in tree.visible:
                visible["folder"] = tree.safe_reference(folder) or None
    return {
        "values": visible,
        "fields": list(fields),
        "editable": list(editable),
        "table_columns": {
            key: {"read": list(_columns(df, "read")), "edit": list(_columns(df, right).keys() & _columns(df, "read").keys())}
            for key, df in fields.items() if df.fieldtype in table_fields
        },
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
    }


def stamp(parent, revision=None, *, current_fields=None):
    values = [str(parent.modified), str(revision.modified) if revision else None]
    if revision:
        if current_fields is None:
            current_fields = _current_revision_fields()
        values.append(sorted(current_fields))
    if revision or parent.docstatus == 1:
        values.append(sorted(df.fieldname for df in parent.meta.fields if cint(df.allow_on_submit)))
    # Native File renames update Link values without touching the Document/Revision timestamp.
    if folder := (revision or parent).get("folder"):
        values.append(folder)
    return fingerprint(values)


def _can_start_working_revision(parent, revision):
    from dinext_dms.revisions import can_edit_current_fields

    return can_edit_current_fields(parent, revision) and not parent.get(c.WORKING)


def _withdrawn(revision):
    publication = revision.get("publication_status")
    outcome = revision.get("approval_outcome")
    if publication or outcome:
        return c.WITHDRAWN in (publication, outcome)
    return not revision.review_requested and revision.workflow_state == c.WITHDRAWN


def _is_working_draft(parent, revision):
    from dinext_dms.revisions import is_unsealed_draft

    return parent.get(c.WORKING) == revision.name and is_unsealed_draft(revision)


def _has_submitted_effective_revision(parent, revision=None):
    effective = parent.get(c.EFFECTIVE)
    if not effective:
        return False
    if revision and effective == revision.name:
        return revision.docstatus == 1
    return frappe.db.get_value(c.REVISION, effective, "docstatus") == 1


def _allows_direct_update(df, *, submitted):
    return not submitted or bool(cint(df.allow_on_submit))


def managed_payload(parent, revision, *, current_fields=None) -> RevisionFieldProjection:
    from dinext_dms.approvals import editable_requests
    from dinext_dms.approver_selection import enabled
    from dinext_dms.revisions import can_edit_current_fields

    user = frappe.session.user
    require_revision(revision, parent=parent)
    rules = _rules(parent.category)
    fields = _fields(parent, rules, "read", include_requests=True)
    if current_fields is None:
        current_fields = _current_revision_fields()
    editable = {}
    if not _withdrawn(revision) and revision.docstatus != 2 and document_allowed(parent, user, "edit", revision=revision):
        edit_working = _is_working_draft(parent, revision)
        start_working = _can_start_working_revision(parent, revision)
        edit_current = can_edit_current_fields(parent, revision)
        permitted_requests = editable_requests(parent, revision)
        submitted_card = _has_submitted_effective_revision(parent, revision)
        for key, df in _fields(parent, rules, "write", include_requests=True).items():
            if key not in fields or not _table_editable(df, "write"):
                continue
            if key in c.APPROVAL_FIELDS and revision.sealed_at:
                continue
            if key in c.WORKFLOW_REQUEST_FIELDS and key not in permitted_requests:
                continue
            if key in SHARED_FIELDS:
                allowed = _allows_direct_update(df, submitted=submitted_card)
            elif edit_working:
                allowed = True
            elif key in current_fields:
                allowed = edit_current and _allows_direct_update(df, submitted=revision.docstatus == 1)
            else:
                allowed = start_working
            if allowed:
                editable[key] = df
    values = _revision_values(parent, revision, {
        key: parent.get(key) for key in SHARED_FIELDS | READ_ONLY if key in fields
    })
    tags = revision_tags.tag_options(revision_tags.assignments((revision.name,))[revision.name])
    values["tags"] = [{"tag": row.name} for row in tags]
    if c.REVISION_AUTHOR in fields:
        values[c.REVISION_AUTHOR] = authors.label(authors.profile(revision.owner))
    context = visible_primary_context(parent, user) or {}
    values.update(party_type=context.get("doctype"), party_name=context.get("name"))
    values["versions"] = []
    values.update({key: cint(revision.get(key)) for key in c.WORKFLOW_REQUEST_FIELDS})
    result = _shape(fields, rules, editable, values, stamp=stamp(parent, revision, current_fields=current_fields))
    result["values"]["__dinext_approver_selection_enabled"] = enabled(revision.category)
    return {
        **result,
        "provider": c.PROVIDER,
        "tags": tags,
        "new_revision_fields": (
            [key for key in editable if key not in SHARED_FIELDS | current_fields]
            if _can_start_working_revision(parent, revision) else []
        ),
    }


def standalone_payload(document, version_name=None) -> FieldProjection:
    document.check_permission("read")
    fields = _fields(document, {}, "read", managed=False)
    editable = {}
    if document.has_permission("write"):
        editable = {
            key: df for key, df in _fields(document, {}, "write", managed=False).items()
            if key in fields and key not in {"versions", "ocr_status", "ocr_content", "current_version"}
            and _table_editable(df, "write") and _allows_direct_update(df, submitted=document.docstatus == 1)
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


def _deny_field_edit(fieldname):
    frappe.throw(_("Field {0} cannot be edited.").format(frappe.bold(frappe.utils.escape_html(fieldname))),
                 frappe.PermissionError)


def _normalized(parent, changes, editable, right, *, previous, importing=False):
    changes = frappe.parse_json(changes) if changes is not None else {}
    if not isinstance(changes, dict):
        frappe.throw(_("Invalid Document fields."))
    result = {}
    for key, value in changes.items():
        df = parent.meta.get_field(key)
        if key not in editable:
            if importing and df and supported_field(df) and (df.read_only or df.fieldtype == "Read Only"):
                continue
            _deny_field_edit(key)
        if key == "folder" and parent.get(c.OWNER_FIELD) == c.PROVIDER and (
            importing or not _unchanged(value, previous.get(key))
        ):
            from dinext_dms.folders import validate_assignment

            value = validate_assignment(value)
        if key == c.EFFECTIVE_DATE:
            from dinext_dms.release import effective_date

            value = effective_date(value)
        if df.fieldtype in table_fields:
            result[key] = _merge_table(parent, df, [] if value is None else value, previous.get(key), right,
                                       importing=importing)
        else:
            result[key] = _value(df, value)
    if c.APPROVAL_FIELDS.intersection(result):
        from dinext_dms.approver_selection import check_links

        check_links(result)
    return result


def validate_values(parent, values, rules=None, *, changes=None, previous=None):
    """Validate a proposed snapshot using standard Document field validators."""
    rules = _rules(parent.category) if rules is None else rules
    proposed = frappe.get_doc(parent.as_dict())
    proposed.update(values)
    for row in [proposed, *proposed.get_all_children()]:
        row._fix_numeric_types()
    for fieldname, rule in rules.items():
        if not cint(rule.required):
            continue
        value = proposed.get(fieldname)
        if value is None or value == [] or isinstance(value, str) and not strip_html(value).strip():
            frappe.throw(_("Field {0} is required for category {1}.").format(
                _(proposed.meta.get_label(fieldname)), frappe.bold(parent.category)), frappe.MandatoryError)
    changed = values if changes is None else changes
    before = frappe.get_doc(parent.as_dict())
    before.update(previous or {})
    proposed._doc_before_save = before
    _validate_conditions(proposed, proposed, before, changed, rules)
    for table in proposed.meta.get_table_fields():
        if table.fieldname not in values:
            continue
        old_rows = {_row_id(row, i): row for i, row in enumerate(before.get(table.fieldname) or ())}
        for index, row in enumerate(proposed.get(table.fieldname) or ()):
            prior = old_rows.get(_row_id(row, index))
            row._doc_before_save = prior
            row_changes = {df.fieldname for df in row.meta.fields if table.fieldname in changed
                           and not _unchanged(row.get(df.fieldname), prior.get(df.fieldname) if prior else None)}
            _validate_conditions(row, proposed, prior, row_changes, {})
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


def _validate_conditions(doc, parent, previous, changes, rules):
    from dinext_dms.document_field_conditions import dependency, run_validator

    executed = set()
    changed_requests = set(c.WORKFLOW_REQUEST_FIELDS).intersection(changes) if doc.doctype == c.DOCUMENT else set()
    for df in doc.meta.fields:
        rule = rules.get(df.fieldname)
        if (not supported_field(df) and df.fieldname not in changed_requests
                or rule and rule.get("visibility") == "Hide"):
            continue
        value = doc.get(df.fieldname)
        changed = df.fieldname in changes and not _unchanged(value, previous.get(df.fieldname) if previous else None)
        condition = df.read_only_depends_on
        if changed and condition:
            if condition.startswith("fn:"):
                run_validator(condition, doc, df, executed)
            elif dependency(condition, doc, parent, df):
                frappe.throw(_("Field {0} cannot be edited.").format(_(df.label)), frappe.PermissionError)
        condition = df.mandatory_depends_on
        if condition and (value in (None, [], "") or isinstance(value, str) and not strip_html(value).strip()):
            if condition.startswith("fn:"):
                run_validator(condition, doc, df, executed)
            elif dependency(condition, doc, parent, df):
                frappe.throw(_("Field {0} is required.").format(_(df.label)), frappe.MandatoryError)


def snapshot_values(proposed, fieldnames):
    return {
        key: _value(proposed.meta.get_field(key), proposed.get(key))
        for key in fieldnames if proposed.meta.has_field(key)
    }


def _populated_revision_fields(doc):
    excluded = SHARED_FIELDS | READ_ONLY | REVISION_IDENTITY_FIELDS | c.APPROVAL_FIELDS | {c.EFFECTIVE_DATE}
    excluded |= _workflow_state_fields()
    return {
        df.fieldname for df in doc.meta.fields
        if supported_field(df) and df.fieldname not in excluded and doc.get(df.fieldname) not in (None, "", [])
    }


def inserted_snapshot(parent, prepared):
    # Native Before Validate/Before Save handlers can populate fields during insert.
    # The release date and selected approvers belong exclusively to the revision.
    local = set(prepared) - c.APPROVAL_FIELDS - {c.EFFECTIVE_DATE}
    return {**prepared, **snapshot_values(parent, local | _populated_revision_fields(parent))}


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


def creation_payload(category=None, company=None, document=None, reuse_original=False, reuse_revision=None) -> CreationFieldsResponse:
    from dinext_dms.access import can_create_document, company_allowed
    from dinext_dms.scope_access import Access, category_level

    user = frappe.session.user
    if document:
        parent = frappe.get_doc(c.DOCUMENT, document)
        require_document(parent, "edit")
        right = "write"
        previous = _carried_fields(parent, reuse_effective=bool(cint(reuse_original)), reuse_revision=reuse_revision)
    else:
        if not (can_create_document(user) and category_level(category, user) == Access.FULL and company_allowed(company, user)):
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
    payload = _shape(fields, rules, editable, values, right=right)
    from dinext_dms.document_field_conditions import dependency

    proposed = frappe.get_doc(parent.as_dict())
    proposed.update(previous)
    return {
        **payload,
        "provider": c.PROVIDER,
        "required": [
            key for key, df in editable.items()
            if df.reqd or cint(rules.get(key, {}).get("required")) or df.mandatory_depends_on and (
                df.mandatory_depends_on.startswith("fn:") or dependency(df.mandatory_depends_on, proposed, proposed, df)
            )
        ],
    }


def _creation_fields(parent, rules, *, right="create"):
    submitted = _has_submitted_effective_revision(parent)
    return {
        key: df for key, df in _fields(parent, rules, right).items()
        if key not in {"title", "document_code"} and key not in ACCESS_FIELDS and _table_editable(df, right)
        and (key not in SHARED_FIELDS or _allows_direct_update(df, submitted=submitted))
    }


def prepare_ingest(parent, title, number, field_values, *, original_sha256, carry_ocr=False, ocr_source_revision=None,
                   importing=False):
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
    previous = parent.as_dict() if parent.is_new() else {**{key: parent.get(key) for key in SHARED_FIELDS}, **carried}
    entered = _normalized(parent, field_values, fields, right, previous=previous, importing=importing)
    if SHARED_FIELDS.intersection(entered) and _has_submitted_effective_revision(parent):
        for key in SHARED_FIELDS.intersection(entered):
            df = fields[key]
            if not _allows_direct_update(df, submitted=True):
                if not _unchanged(_value(df, entered[key]), _value(df, previous.get(key))):
                    _deny_field_edit(key)
                entered.pop(key)
    extras = {
        key: value for key, value in {**carried, **entered}.items()
        if parent.meta.has_field(key) and key not in SHARED_FIELDS | READ_ONLY | {"title", "document_code"}
    }
    dates = {key: value for key, value in entered.items() if key in {"expiry_date", "review_date"}}
    if dates:
        from dinext_dms.lifecycle import document_dates

        document_dates(dates.get("expiry_date", parent.expiry_date), dates.get("review_date", parent.review_date))
    if parent.is_new():
        if not parent.name:
            set_new_name(parent)
        if not number:
            number = parent.document_code = parent.name
    proposed = validate_values(parent, {**extras, **dates, "title": title, "document_code": number}, rules,
                               changes=entered, previous=previous)
    snapshot_keys = set(extras)
    if parent.is_new():
        snapshot_keys.update(_populated_revision_fields(proposed))
        initial = snapshot_values(proposed, snapshot_keys | dates.keys())
        parent.update(initial)
        parent.dont_update_if_missing.extend(key for key in entered if proposed.get(key) is None)
        for df in parent.meta.get_table_fields():
            for row, cells in zip(parent.get(df.fieldname) or (), initial.get(df.fieldname) or ()):
                row.dont_update_if_missing.extend(key for key, value in cells.items() if value is None)
        parent.set(c.EFFECTIVE_DATE, None)
        for name in c.APPROVAL_FIELDS:
            parent.set(name, [])
    elif dates:
        frappe.db.set_value(c.DOCUMENT, parent.name, snapshot_values(proposed, dates))
    return number, snapshot_values(proposed, snapshot_keys)


def edit_managed(document, revision_name, changes, expected, *, operation_id, legacy=False) -> EditDocumentResponse:
    from document_management.frappe_document_management.utils.document_provider import provider_write
    from dinext_dms.approver_selection import sync_draft
    from dinext_dms.ingestion import _plain_text, ingest
    from dinext_dms.revisions import (
        allow_revision_write, revision_fields, save_current_fields, update_draft_requests, write_snapshot,
    )
    from dinext_dms.lifecycle import document_dates
    from dinext_dms import checklists

    frappe.db.get_value("User", frappe.session.user, "name", for_update=True)
    from dinext_dms.access import require_revision_edit

    parent = frappe.get_doc(c.DOCUMENT, document, for_update=True)
    revision = frappe.get_doc(c.REVISION, revision_name, for_update=True)
    require_revision_edit(revision, parent=parent)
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
    old_values = revision_fields(revision)
    request_values = {key: cint(revision.get(key)) for key in c.WORKFLOW_REQUEST_FIELDS}
    previous = {**old_values, **{key: parent.get(key) for key in SHARED_FIELDS}, **request_values}
    submitted = frappe.parse_json(changes) if changes is not None else {}
    checklist_changes = submitted.pop(checklists.CHANGE, None)
    changes = {}
    for key, value in _normalized(parent, submitted, editable, "write", previous=previous).items():
        df = parent.meta.get_field(key)
        old = _value(df, previous.get(key)) if df.fieldtype in table_fields else payload["values"].get(key)
        if not _unchanged(_value(df, value), old):
            changes[key] = value
    dates = {key: changes[key] for key in ("expiry_date", "review_date") if key in changes}
    if dates:
        document_dates(dates.get("expiry_date", parent.expiry_date), dates.get("review_date", parent.review_date))
    title = _plain_text(changes["title"], "Title", required=True) if "title" in changes else revision.title
    number = (
        _plain_text(changes["document_code"], "Document Number")
        if "document_code" in changes else revision.document_number or ""
    )
    requests = {key: changes[key] for key in c.WORKFLOW_REQUEST_FIELDS if key in changes}
    revised = {
        key: value for key, value in changes.items()
        if key not in SHARED_FIELDS | REVISION_IDENTITY_FIELDS and key not in requests
    }
    shared = {key: value for key, value in changes.items() if key in SHARED_FIELDS}
    proposed = validate_values(
        parent, {**old_values, **request_values, **revised, **requests, **shared, "title": title, "document_code": number},
        changes=changes, previous={**previous, "title": revision.title, "document_code": revision.document_number},
    )
    identity_changed = title != revision.title or number != (revision.document_number or "")
    if checklist_changes is not None:
        checklists.apply_changes(revision, checklist_changes)
    if _is_working_draft(parent, revision):
        if revised or identity_changed:
            revision.title, revision.document_number = title, number
            write_snapshot(parent, revision, snapshot_values(proposed, old_values.keys() | revised.keys()))
        if revised or requests or identity_changed or checklist_changes is not None or c.APPROVAL_FIELDS.intersection(old_values):
            update_draft_requests(revision, requests)
            sync_draft(revision)
            if checklist_changes is not None:
                checklists.save_revision(revision, "draft")
            else:
                with allow_revision_write(mode="draft"):
                    revision.save(ignore_permissions=True)
            if "ocr_content" in revised:
                from dinext_dms.tagging import enqueue_revision_tags

                enqueue_revision_tags(parent.name, revision=revision.name)
            if "folder" in revised and not parent.get(c.EFFECTIVE):
                parent.folder = revision.folder
                frappe.db.set_value(c.DOCUMENT, parent.name, "folder", parent.folder, update_modified=False)
    elif identity_changed or (revised.keys() | requests.keys()) - current_fields:
        if checklist_changes is not None:
            checklists.save_revision(revision, "current_fields")
        revision = ingest(
            existing_original=revision, operation_id=operation_id, title=title, document_number=number,
            document=parent.name, field_values={key: submitted[key] for key in revised}, carry_ocr=True,
            workflow_requests=requests,
        )
        parent.reload()
    elif revised or requests:
        save_current_fields(
            parent, revision, snapshot_values(proposed, revised), requests=requests,
            checklists_changed=checklist_changes is not None,
        )
    elif checklist_changes is not None:
        checklists.save_revision(revision, "current_fields")
    if shared:
        parent.update(snapshot_values(proposed, shared))
        parent.flags.ignore_mandatory = True  # The projection with revision values passed the standard check.
        with provider_write(c.PROVIDER):
            parent.save(ignore_permissions=True)
    return {"document": parent.name, "revision": revision.name}


def edit_standalone(document, changes, expected) -> EditDocumentResponse:
    payload = standalone_payload(document)
    document.check_permission("write")
    if expected != payload["stamp"]:
        frappe.throw(_("The document changed. Reopen it before saving."), frappe.TimestampMismatchError)
    before = frappe.get_doc(document.as_dict())
    updates = _normalized(document, changes, payload["editable"], "write", previous=document)
    proposed = validate_values(document, updates, {}, changes=updates, previous=before.as_dict())
    document.update({key: proposed.get(key) for key in updates})
    document.save()
    return {"document": document.name}
