"""Verify managed files, revision pointers and decision records after restoring a site."""

import frappe

from dinext_dms import constants as c
from dinext_dms.revisions import verify_snapshot


def verify_recovery():
    frappe.only_for("System Manager")
    issues = []
    count = 0
    for name in frappe.get_all(
        c.DOCUMENT, filters={c.OWNER_FIELD: c.PROVIDER}, pluck="name"
    ):
        parent = frappe.get_doc(c.DOCUMENT, name)
        for field in (c.EFFECTIVE, c.WORKING):
            pointer = parent.get(field)
            if pointer and frappe.db.get_value(c.REVISION, pointer, "document") != name:
                issues.append({"document": name, "revision": pointer, "check": field})

        for revision in frappe.get_all(
            c.REVISION, filters={"document": name, "sealed_at": ("is", "set")}, pluck="name"
        ):
            record = frappe.get_doc(c.REVISION, revision)
            count += 1
            try:
                verify_snapshot(parent, record)
            except (OSError, frappe.ValidationError, frappe.DoesNotExistError):
                issues.append({"revision": revision, "check": "content"})
            if record.management_mode == c.CONTROLLED:
                filters = {"reference_doctype": c.REVISION, "reference_name": revision}
                for source in ("Workflow Process", "Workflow Task"):
                    if not frappe.db.exists(source, filters):
                        issues.append({"revision": revision, "check": source})

        for row in frappe.get_all(
            c.REFERENCE,
            filters={"document": name},
            fields=["name", "revision", "target_doctype", "target_name"],
        ):
            if not frappe.db.exists(row.target_doctype, row.target_name):
                issues.append({"reference": row.name, "check": "business context"})
            if row.revision and frappe.db.get_value(c.REVISION, row.revision, "document") != name:
                issues.append({"reference": row.name, "check": "pinned revision"})
    return {"sealed_revisions": count, "issues": issues}
