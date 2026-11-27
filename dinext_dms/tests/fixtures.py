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


def seed_revision_workflow_scenarios(password=None):
    """Create isolated pending revisions for the approval and acknowledgment Cypress scenarios."""
    from dinext_common.workflow_approval.api import vote

    from dinext_dms.approvals import request_review
    from dinext_dms.ingestion import ingest

    seed(password, with_workflow=False)
    for user in (REVIEWER_1, REVIEWER_2):
        if c.ACKNOWLEDGER not in frappe.get_roles(user):
            frappe.get_doc("User", user).add_roles(c.ACKNOWLEDGER)
    actor = frappe.session.user
    run = frappe.generate_hash(length=12)
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Workflow {run}")
    for user in (REVIEWER_1, REVIEWER_2):
        frappe.share.add("Project", project, user, read=1)

    def draft(prefix, document=None):
        frappe.set_user(AUTHOR)
        result = ingest(
            title=f"DMS workflow {prefix} {run}",
            document_number=f"DMS-{prefix}-{run}",
            operation_id=frappe.generate_hash(length=25),
            filename=f"{prefix}.txt",
            content=f"Synthetic DMS Workflow {prefix} {run}".encode(),
            document=document,
            company=None if document else COMPANY,
            category=None if document else CONTROLLED_CATEGORY,
            management_mode=None if document else c.CONTROLLED,
            primary_doctype=None if document else "Project",
            primary_name=None if document else project,
        )
        return request_review(result.name, frappe.generate_hash(length=25))

    def approve(revision):
        for user in (REVIEWER_1, REVIEWER_2):
            frappe.set_user(user)
            task = frappe.db.get_value(
                "Workflow Task", {"reference_name": revision.name, "approver": user, "status": "Working"}, "name",
            )
            vote(task, action=c.APPROVE_ACTION, request_id=frappe.generate_hash(length=25))

    try:
        decision = draft("decision")
        rework = draft("rework")
        first = draft("ack-v1")
        approve(first)
        second = draft("ack-v2", first.document)
        approve(second)
        return {
            "project": project, "decision": decision.name, "decisionDocument": decision.document,
            "rework": rework.name, "reworkDocument": rework.document,
            "document": first.document, "v1": first.name, "v2": second.name, "title": second.title,
        }
    finally:
        frappe.set_user(actor)
