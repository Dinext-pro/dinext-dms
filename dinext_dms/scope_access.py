"""Access assignments shared by DMS documents, revisions and File folders."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from enum import IntEnum
from typing import NamedTuple

import frappe
from frappe import _
from frappe.permissions import ALL_USER_ROLE
from frappe.utils import cint

from document_management.frappe_document_management.utils.document_access import get_user_departments

from dinext_dms import constants as c

FOLDER_ACCESS = "Dinext DMS Folder Access"
FULL_ROLES = "custom_dinext_full_roles"
FULL_DEPARTMENTS = "custom_dinext_full_departments"
ROLE_ROWS = "roles_with_access"
DEPARTMENT_ROWS = "departments_with_access"
IS_DMS = "custom_dinext_is_dms"
HOME = "Home"
SYSTEM_FOLDERS = {HOME, "Home/Attachments"}
_ASSIGNMENTS = {
    "read_roles": "Role", "full_roles": "Role",
    "read_departments": "Department", "full_departments": "Department",
}
_WRITING = ContextVar("dinext_dms_folder_access_write", default=None)


class Access(IntEnum):
    DENY = 0
    READ = 1
    FULL = 2


class FolderAccessConflict(frappe.TimestampMismatchError):
    """The folder permissions changed after the editor opened."""

    http_status_code = 409


class Subject(NamedTuple):
    roles: frozenset
    departments: frozenset


def unavailable():
    frappe.throw(_("Folder access settings are unavailable."), frappe.PermissionError)


def deny_direct_access(*args, **kwargs):
    return False


def hide_direct_access(*args, **kwargs):
    return frappe.qb.DocType(FOLDER_ACCESS).name.isnull().get_sql(
        with_namespace=True, quote_char="`"
    )


@contextmanager
def _internal_write(folder):
    token = _WRITING.set(folder)
    try:
        yield
    finally:
        _WRITING.reset(token)
        frappe.local.dinext_dms_access_folders = None


def internal_write_allowed(folder):
    return bool(folder and _WRITING.get() == folder)


def require_internal_write(folder):
    if not internal_write_allowed(folder):
        unavailable()


def rows(doc, field, key):
    return {row.get(key) for row in doc.get(field) or () if row.get(key)}


def category_assignments(doc):
    full_roles = rows(doc, FULL_ROLES, "role")
    full_departments = rows(doc, FULL_DEPARTMENTS, "department")
    return {
        "read_roles": rows(doc, ROLE_ROWS, "role") - full_roles,
        "read_departments": rows(doc, DEPARTMENT_ROWS, "department") - full_departments,
        "full_roles": full_roles,
        "full_departments": full_departments,
    }


def assignment_level(assignments, subject):
    if (subject.roles.intersection(assignments["read_roles"])
            or subject.departments.intersection(assignments["read_departments"])):
        return Access.READ
    if (subject.roles.intersection(assignments["full_roles"])
            or subject.departments.intersection(assignments["full_departments"])):
        return Access.FULL
    return Access.DENY


def validate_category(doc, method=None):
    for field, full, key in (
        (ROLE_ROWS, FULL_ROLES, "role"), (DEPARTMENT_ROWS, FULL_DEPARTMENTS, "department"),
    ):
        if not rows(doc, full, key) <= rows(doc, field, key):
            frappe.throw(_("Full access assignments must also be included in category access."))
    if doc.meta.has_field("custom_dinext_access_initialized"):
        doc.custom_dinext_access_initialized = 1


def subject_for(user, user_roles=None):
    return Subject(frozenset(frappe.get_roles(user) if user_roles is None else user_roles),
                   frozenset(get_user_departments(user)))


def category_level(name, user, user_roles=None):
    if not name or not user or user == "Guest":
        return Access.DENY
    try:
        doc = frappe.get_cached_doc(c.CATEGORY, name)
    except frappe.DoesNotExistError:
        frappe.clear_last_message()
        return Access.DENY
    if user == "Administrator":
        return Access.FULL
    if cint(doc.get("only_me")) and doc.owner != user:
        return Access.DENY
    assignments = category_assignments(doc)
    departments = (get_user_departments(user)
                   if assignments["read_departments"] or assignments["full_departments"] else ())
    return assignment_level(assignments, Subject(
        frozenset(frappe.get_roles(user) if user_roles is None else user_roles), frozenset(departments)
    ))


def _blank_assignments():
    return {key: [] for key in _ASSIGNMENTS}


@frappe.whitelist(methods=["GET"])
def get_category_access_subjects(doctype: str, text: str = "", category: str = ""):
    if category:
        frappe.get_doc(c.CATEGORY, category).check_permission("write")
    elif not frappe.has_permission(c.CATEGORY, "create"):
        raise frappe.PermissionError
    return search_access_subjects(doctype, text)


def search_access_subjects(doctype, text):
    if doctype not in _ASSIGNMENTS.values():
        raise frappe.PermissionError
    if not frappe.db.exists("DocType", doctype):
        return []
    names = frappe.get_all(doctype, filters={"name": ("like", "%" + text[:140] + "%")},
                           pluck="name", order_by="name", limit_page_length=20)
    return [{"value": name, "description": ""} for name in names]


def normalize_assignments(data):
    if not isinstance(data, dict) or data.keys() != _ASSIGNMENTS.keys():
        frappe.throw(_("Invalid folder access settings."))
    result = {}
    for key, doctype in _ASSIGNMENTS.items():
        values = data[key]
        if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
            frappe.throw(_("Invalid folder access settings."))
        result[key] = sorted(set(values))
        if values and len(frappe.get_all(doctype, filters={"name": ("in", result[key])},
                                         pluck="name", limit_page_length=0)) != len(result[key]):
            frappe.throw(_("One or more access assignments are unavailable."))
    for key in ("roles", "departments"):
        if set(result[f"read_{key}"]).intersection(result[f"full_{key}"]):
            frappe.throw(_("Choose one access level per role or department."))
    return result


def is_dms_folder(row):
    return (row and cint(row.get("is_folder")) and cint(row.get(IS_DMS)) and row.name not in SYSTEM_FOLDERS
            and not cint(row.get("is_home_folder")) and not cint(row.get("is_attachments_folder")))


class FolderPolicies:
    """Resolve each ancestor chain once for the current set of physical folders."""

    def __init__(self, folders=None):
        self.folders = folders if folders is not None else {
            row.name: row for row in frappe.get_all("File", filters={"is_folder": 1}, fields=[
                "name", "folder", "is_folder", IS_DMS, "is_home_folder", "is_attachments_folder",
            ], limit_page_length=0)
        }
        rows = frappe.get_all(FOLDER_ACCESS, fields=["name", "folder", "inherit", "assignments", "modified"],
                              limit_page_length=0)
        self.settings = {row.folder: row for row in rows}
        self.names = {row.name: row.folder for row in rows}
        self.sources = {}
        self.levels = {}

    def source(self, folder):
        if not folder:
            return ""
        pending, seen = [], set()
        current = folder
        while current and current not in self.sources and current not in seen:
            row = self.folders.get(current)
            if not row:
                break
            if current == HOME and not row.folder:
                self.sources[current] = ""
                break
            pending.append(current)
            seen.add(current)
            current = row.folder
        source = self.sources.get(current)
        for name in reversed(pending):
            record = self.settings.get(name)
            if source is not None and is_dms_folder(self.folders[name]) and record and not cint(record.inherit):
                source = name
            self.sources[name] = source
        return source

    def level(self, folder, user):
        key = (folder, user)
        if key in self.levels:
            return self.levels[key]
        source = self.source(folder)
        if source is None or not user or user == "Guest":
            level = Access.DENY
        elif not source or user == "Administrator":
            level = Access.FULL
        else:
            try:
                assignments = json.loads(self.settings[source].assignments or "{}")
                level = assignment_level(assignments, subject_for(user))
            except (ValueError, TypeError, KeyError):
                level = Access.DENY
        self.levels[key] = level
        return level

    def reference(self, folder):
        row = self.settings.get(folder)
        return row.name if row else None

    def resolve(self, identity):
        return self.names.get(identity, identity)


def folder_policies():
    cached = getattr(frappe.local, "dinext_dms_access_folders", None)
    if cached is None:
        cached = FolderPolicies()
        if getattr(frappe.local, "request", None):
            frappe.local.dinext_dms_access_folders = cached
    return cached


def folder_level(folder, user):
    if not folder:
        return Access.FULL
    return folder_policies().level(folder, user)


def scope_level(category, folder, user, user_roles=None):
    category_access = category_level(category, user, user_roles) if category else Access.FULL
    return min(category_access, folder_level(folder, user))


def settings_row(folder, *, lock=False):
    row = frappe.db.get_value(FOLDER_ACCESS, {"folder": folder}, "name", for_update=lock)
    return frappe.get_doc(FOLDER_ACCESS, row) if row else None


def ensure_settings(folder):
    if not settings_row(folder, lock=True):
        with _internal_write(folder):
            frappe.get_doc({"doctype": FOLDER_ACCESS, "folder": folder, "inherit": 1}).insert(
                ignore_permissions=True
            )


def remove_settings(folder):
    if record := settings_row(folder, lock=True):
        with _internal_write(folder):
            record.delete(ignore_permissions=True, delete_permanently=True)


def settings_payload(folder, user):
    policies = folder_policies()
    record = policies.settings.get(folder)
    inherit = not record or bool(cint(record.inherit))
    source = policies.source(policies.folders[folder].folder)
    own = json.loads(record.assignments or "{}") if record else {}
    inherited = {}
    source_label = None
    from dinext_dms.folders import readable_folder
    if source and policies.level(source, user) >= Access.READ and readable_folder(source):
        inherited = json.loads(policies.settings[source].assignments or "{}")
        source_label = frappe.db.get_value("File", source, "file_name")
    return {
        "inherit": inherit,
        "version": str(record.modified) if record else "",
        "assignments": {**_blank_assignments(), **own},
        "inherited": {**_blank_assignments(), **inherited},
        "source_label": source_label,
    }


def check_settings_version(folder, payload):
    if not isinstance(payload, dict) or payload.keys() != {"inherit", "assignments", "version"}:
        frappe.throw(_("Invalid folder access settings."))
    if type(payload["inherit"]) is not bool or not isinstance(payload["version"], str):
        frappe.throw(_("Invalid folder access settings."))
    record = settings_row(folder, lock=True)
    if payload["version"] != (str(record.modified) if record else ""):
        frappe.throw(_("Folder access changed. Reopen the settings and try again."), FolderAccessConflict)
    return record


def save_settings(folder, payload):
    record = check_settings_version(folder, payload)
    values = normalize_assignments(payload["assignments"])
    inherit = payload["inherit"]
    if record and (bool(record.inherit), json.loads(record.assignments or "{}")) == (inherit, values):
        return
    with _internal_write(folder):
        if not record:
            record = frappe.get_doc({"doctype": FOLDER_ACCESS, "folder": folder})
        record.inherit = int(inherit)
        record.assignments = json.dumps(values, ensure_ascii=False, sort_keys=True)
        if record.is_new():
            record.insert(ignore_permissions=True)
        else:
            record.save(ignore_permissions=True)


def guard_internal_route(request=None):
    """Frappe can skip record permissions on an administrative operation."""
    from urllib.parse import unquote

    path = unquote((request or frappe.request).path)
    for prefix in ("/api/resource/", "/api/v1/resource/", "/api/v2/document/"):
        if path.startswith(prefix) and path[len(prefix):].partition("/")[0] == FOLDER_ACCESS:
            unavailable()
    data = frappe.form_dict
    if any(data.get(field) == FOLDER_ACCESS for field in
           ("doctype", "dt", "reference_doctype", "report_doctype", "parenttype")):
        unavailable()
