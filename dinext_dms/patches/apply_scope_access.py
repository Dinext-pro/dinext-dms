"""Convert existing categories, folders and public originals to scoped access."""

import frappe
from frappe import _
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from dinext_dms import attachment_sources, constants as c, scope_access
from dinext_dms.file_access import protect_original, public_original_conflict, scoped_attachment
from dinext_dms.setup import _category_permission_fields, configure_file_marker


def _originals():
    names = set(frappe.get_all("File", {
        scope_access.IS_DMS: 1, "is_folder": 0, "is_private": 0,
    }, pluck="name", limit_page_length=0))
    sources = frappe.get_all(c.REVISION, filters={"source_evidence": ("is", "set")},
                            fields=["source_evidence"], limit_page_length=0)
    candidates = names | {name for row in sources if (name := attachment_sources.source_file(row))}
    contexts = [["File", "attached_to_doctype", "in", (c.DOCUMENT, c.VERSION, c.REVISION)]]
    if candidates:
        contexts.append(["File", "name", "in", sorted(candidates)])
    originals = frappe.get_all("File", filters={"is_private": 0, "is_folder": 0}, or_filters=contexts,
                               fields=["*"], limit_page_length=0)
    return [row for row in originals if scoped_attachment(row) or any(attachment_sources.registered_documents(row))]


def _legacy_category_report():
    filters = ({"custom_dinext_access_initialized": 0}
               if frappe.db.has_column(c.CATEGORY, "custom_dinext_access_initialized") else {})
    current = set(frappe.get_all(c.CATEGORY, filters=filters, pluck="name", limit_page_length=0))
    assignments = {}
    for child, field in (("Document Role Access", scope_access.ROLE_ROWS),
                         ("Document Department Access", scope_access.DEPARTMENT_ROWS)):
        assignments[field] = set(frappe.get_all(child, filters={"parenttype": c.CATEGORY, "parentfield": field},
                                                pluck="parent", limit_page_length=0))
    roles = assignments[scope_access.ROLE_ROWS]
    departments = assignments[scope_access.DEPARTMENT_ROWS]
    return {"legacy_categories": len(current), "open_categories": sorted(current - roles - departments),
            "role_or_department_categories": sorted(current & roles & departments)}


def preflight():
    """Report conflicts and the change in category matching without writing data."""
    report = _legacy_category_report()
    if not frappe.db.has_column("File", scope_access.IS_DMS):
        return {**report, "public_originals": [], "conflicts": []}
    originals = _originals()
    conflicts = []
    for row in originals:
        if public_original_conflict(row):
            conflicts.append(row.name)
    return {**report, "public_originals": [row.name for row in originals], "conflicts": conflicts}


def execute():
    create_custom_fields({c.CATEGORY: _category_permission_fields()}, update=True)
    configure_file_marker()
    plan = preflight()
    if plan["conflicts"]:
        frappe.throw(_("Resolve shared or external DMS originals before migrating. Check File records {0}.").format(
            ", ".join(plan["conflicts"])
        ))
    for name in frappe.get_all(c.CATEGORY, filters={"custom_dinext_access_initialized": 0},
                               pluck="name", limit_page_length=0):
        doc = frappe.get_doc(c.CATEGORY, name, for_update=True)
        role_names = scope_access.rows(doc, scope_access.ROLE_ROWS, "role")
        dept_names = scope_access.rows(doc, scope_access.DEPARTMENT_ROWS, "department")
        if not role_names and not dept_names:
            role_names = {scope_access.ALL_USER_ROLE}
            doc.append(scope_access.ROLE_ROWS, {"role": scope_access.ALL_USER_ROLE})
        doc.set(scope_access.FULL_ROLES, [{"role": role} for role in sorted(role_names)])
        doc.set(scope_access.FULL_DEPARTMENTS, [{"department": name} for name in sorted(dept_names)])
        doc.save(ignore_permissions=True)
    for row in frappe.get_all("File", filters={"is_folder": 1, scope_access.IS_DMS: 1},
                              fields=["name", "is_folder", scope_access.IS_DMS], limit_page_length=0):
        if scope_access.is_dms_folder(row):
            frappe.db.get_value("File", row.name, "name", for_update=True)
            scope_access.ensure_settings(row.name)
    for name in sorted(plan["public_originals"]):
        protect_original(frappe.get_doc("File", name, for_update=True))
