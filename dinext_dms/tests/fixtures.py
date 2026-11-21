"""Synthetic records for the local DMS acceptance site."""

import frappe
from frappe.utils.password import update_password

from dinext_dms import constants as c
from dinext_dms.workflow_setup import create_controlled_workflow

COMPANY = "DMS Acceptance Company"
ARCHIVE_CATEGORY = "DMS Acceptance Archive"
CONTROLLED_CATEGORY = "DMS Acceptance Controlled"
AUTHOR = "dms-editor@example.test"
REVIEWER_1 = "dms-reviewer-1@example.test"
REVIEWER_2 = "dms-reviewer-2@example.test"
READER = "dms-reader@example.test"
RESTRICTED = "dms-restricted@example.test"


def seed(password=None, *, with_workflow=True):
    if not frappe.conf.allow_tests:
        frappe.throw(frappe._("Use a dedicated test site."), frappe.PermissionError)
    frappe.only_for("System Manager")
    if not frappe.db.exists("Warehouse Type", "Transit"):
        frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert()
    if not frappe.db.exists("Company", COMPANY):
        frappe.get_doc(
            {
                "doctype": "Company",
                "company_name": COMPANY,
                "abbr": "DMSA",
                "country": "United States",
                "default_currency": "USD",
            }
        ).insert()
    for name, mode in ((ARCHIVE_CATEGORY, c.ARCHIVE), (CONTROLLED_CATEGORY, c.CONTROLLED)):
        if not frappe.db.exists(c.CATEGORY, name):
            frappe.get_doc(
                {
                    "doctype": c.CATEGORY,
                    "category_name": name,
                    c.CATEGORY_MODE: mode,
                    "roles_with_access": [{"role": c.READER}],
                }
            ).insert()
    for user, assignments in (
        (AUTHOR, [c.READER, c.EDITOR, c.REGISTRAR]),
        (REVIEWER_1, [c.READER, c.APPROVER]),
        (REVIEWER_2, [c.READER, c.APPROVER]),
        (READER, [c.READER]),
        (RESTRICTED, [c.APPROVER]),
    ):
        if not frappe.db.exists("User", user):
            frappe.get_doc(
                {
                    "doctype": "User",
                    "email": user,
                    "first_name": user.split("@")[0],
                    "user_type": "System User",
                    "send_welcome_email": 0,
                    "roles": [{"role": role} for role in assignments],
                }
            ).insert()
        if not frappe.db.exists("User Permission", {"user": user, "allow": "Company", "for_value": COMPANY}):
            frappe.get_doc(
                {
                    "doctype": "User Permission",
                    "user": user,
                    "allow": "Company",
                    "for_value": COMPANY,
                }
            ).insert()
        if password:
            update_password(user, password)
    if with_workflow:
        from dinext_common.workflow_approval.scenarios.metadata import next_selection_order

        create_controlled_workflow(
            name="DMS Acceptance All", category=CONTROLLED_CATEGORY, selection_order=next_selection_order(c.REVISION)
        )
    return {"company": COMPANY, "archive": ARCHIVE_CATEGORY, "controlled": CONTROLLED_CATEGORY}


def seed_attachment_project(title="DMS Acceptance Attachment Source"):
    if not frappe.conf.allow_tests:
        frappe.throw(frappe._("Use a dedicated test site."), frappe.PermissionError)
    frappe.only_for("System Manager")
    name = frappe.db.get_value("Project", {"project_name": title, "company": COMPANY})
    if not name:
        project = frappe.get_doc({"doctype": "Project", "project_name": title, "company": COMPANY})
        for fieldname in ("project_type", "custom_payment_scheme"):
            field = project.meta.get_field(fieldname)
            if field and field.reqd and field.fieldtype == "Link" and not project.get(fieldname):
                project.set(
                    fieldname,
                    frappe.db.get_value("Project", "DMS-LOCAL-DEMO", fieldname)
                    or frappe.db.get_value(field.options, {}, "name"),
                )
        explicit_name = "DMS-" + frappe.generate_hash(length=12) if project.meta.autoname.lower() == "prompt" else None
        name = project.insert(set_name=explicit_name).name
    frappe.share.add("Project", name, AUTHOR, read=1, write=1)
    return name
