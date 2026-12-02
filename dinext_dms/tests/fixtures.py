"""Synthetic records for the local DMS acceptance site."""

import frappe
from frappe.utils.password import update_password

from dinext_dms import constants as c
from dinext_dms.workflow_setup import _action, create_controlled_workflow, next_selection_order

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
    for name in (ARCHIVE_CATEGORY, CONTROLLED_CATEGORY):
        if not frappe.db.exists(c.CATEGORY, name):
            frappe.get_doc(
                {
                    "doctype": c.CATEGORY,
                    "category_name": name,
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


def create_ui_escalation_workflow(category, *, name="DMS Upstream UI Escalation (revision lifecycle)"):
    """Create the sidebar escalation scenario for a synthetic document category."""
    if not frappe.conf.allow_tests:
        frappe.throw(frappe._("Use a dedicated test site."), frappe.PermissionError)
    frappe.only_for("System Manager")
    if frappe.db.exists("Workflow", name):
        return name

    state = "DMS Escalated Review"
    action = "DMS Escalate Review"
    if not frappe.db.exists("Workflow State", state):
        frappe.get_doc(doctype="Workflow State", workflow_state_name=state, style="Warning").insert()
    if not frappe.db.exists("Workflow Action Master", action):
        frappe.get_doc(doctype="Workflow Action Master", workflow_action_name=action).insert()

    create_controlled_workflow(name, category=category, selection_order=next_selection_order())
    route = frappe.get_doc("Workflow", name)
    route.append("states", {
        "state": state,
        "doc_status": "0",
        "allow_edit": c.APPROVER,
        "is_optional_state": 1,
    })
    route.append("transitions", _action(c.PENDING, action, state, c.APPROVER))
    route.append("transitions", _action(
        state, c.APPROVE_ACTION, c.APPROVED, c.APPROVER, custom_parallel_approval_policy="All"
    ))
    route.save()
    return name


def seed_attachment_project(title="DMS Acceptance Attachment Source", *, editor=AUTHOR):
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
    frappe.share.add("Project", name, editor, read=1, write=1)
    return name


def seed_revision_workflow_scenarios(password=None):
    """Create isolated pending revisions for the approval and acknowledgment Cypress scenarios."""
    from dinext_common.workflow_approval.api import vote

    from dinext_dms.approvals import request_review
    from dinext_dms.ingestion import ingest

    seed(password)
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
        frappe.set_user(AUTHOR)
        direct = ingest(
            title=f"DMS-LOCAL-DEMO Direct Submit {run}",
            document_number=f"DMS-direct-{run}",
            operation_id=frappe.generate_hash(length=25),
            filename="direct.txt",
            content=f"Synthetic direct submission {run}".encode(),
            company=COMPANY,
            category=ARCHIVE_CATEGORY,
            primary_doctype="Project",
            primary_name=project,
        )
        first = draft("ack-v1")
        approve(first)
        second = draft("ack-v2", first.document)
        approve(second)
        delegate_first = draft("delegate")
        approve(delegate_first)
        delegate = draft("delegate-v2", delegate_first.document)
        return {
            "delegateTitle": delegate_first.title, "delegateRevision": delegate.name,
            "delegateDocument": delegate.document,
            "delegateReviewerLabel": frappe.db.get_value("User", REVIEWER_1, "full_name"),
            "project": project, "decision": decision.name, "decisionDocument": decision.document,
            "directDocument": direct.document, "directRevision": direct.name,
            "rework": rework.name, "reworkDocument": rework.document,
            "document": first.document, "v1": first.name, "v2": second.name, "title": second.title,
        }
    finally:
        frappe.set_user(actor)


def seed_revision_exit_scenarios(password=None):
    """Create isolated sidebar withdrawal, discard, and status fixtures."""
    from dinext_common.workflow_approval.api import vote

    from dinext_dms.approvals import request_review
    from dinext_dms.ingestion import ingest
    from dinext_dms.revisions import register_archive

    seed(password, with_workflow=False)
    actor = frappe.session.user
    run = frappe.generate_hash(length=10)
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Revision Exit {run}")
    category = frappe.get_doc({
        "doctype": c.CATEGORY,
        "category_name": f"DMS Acceptance Withdrawal {run}",
        c.CATEGORY_MODE: c.CONTROLLED,
        "roles_with_access": [{"role": c.READER}],
    }).insert().name
    for user in (REVIEWER_1, REVIEWER_2):
        frappe.share.add("Project", project, user, read=1)

    withdraw_action = "DMS Acceptance Recall Revision"
    if not frappe.db.exists("Workflow Action Master", withdraw_action):
        frappe.get_doc({
            "doctype": "Workflow Action Master",
            "workflow_action_name": withdraw_action,
        }).insert()

    workflow = create_controlled_workflow(
        f"DMS Acceptance Withdrawal {run}", category=category, selection_order=next_selection_order(),
    )
    route = frappe.get_doc("Workflow", workflow)
    withdrawal = next(row for row in route.transitions if row.next_state == c.WITHDRAWN)
    withdrawal.action = withdraw_action
    route.save()

    standalone = frappe.get_doc({
        "doctype": c.DOCUMENT,
        "title": f"DMS-LOCAL-DEMO Standalone Status {run}",
        "only_me": 1,
        "party_type": "Project",
        "party_name": project,
    }).insert().name

    def draft(label, *, category_name, document=None):
        frappe.set_user(AUTHOR)
        return ingest(
            title=f"DMS-LOCAL-DEMO {label} {run}",
            operation_id=frappe.generate_hash(length=25),
            filename=f"{label}.txt",
            content=f"Synthetic DMS revision exit {label} {run}".encode(),
            document=document,
            company=None if document else COMPANY,
            category=None if document else category_name,
            primary_doctype=None if document else "Project",
            primary_name=None if document else project,
        )

    try:
        initial = draft("Control effective", category_name=category)
        reviewed = request_review(initial.name, frappe.generate_hash(length=25))
        for user in (REVIEWER_1, REVIEWER_2):
            frappe.set_user(user)
            task = frappe.db.get_value(
                "Workflow Task",
                {"reference_doctype": c.REVISION, "reference_name": reviewed.name, "approver": user, "status": "Working"},
                "name",
            )
            vote(task, action=c.APPROVE_ACTION, request_id=frappe.generate_hash(length=25))
        working = draft("Recall in Workflow", category_name=category, document=initial.document)
        request_review(working.name, frappe.generate_hash(length=25))
        archive = draft("Archive effective", category_name=ARCHIVE_CATEGORY)
        register_archive(archive.name, frappe.generate_hash(length=25))
        discard = draft("Discard draft", category_name=ARCHIVE_CATEGORY, document=archive.document)
        return {
            "withdrawAction": withdraw_action,
            "withdrawal": {"document": initial.document, "effective": initial.name, "revision": working.name},
            "discard": {"document": archive.document, "effective": archive.name, "revision": discard.name},
            "standalone": standalone,
        }
    finally:
        frappe.set_user(actor)


def seed_document_form_scenarios():
    """Create a visible PDF, a private successor and a separate controlled revision for UI tests."""
    from dinext_dms.approvals import request_review
    from dinext_dms.ingestion import ingest
    from dinext_dms.revisions import register_archive
    from dinext_dms.tests.test_thumbnails import sample_pdf

    seed(with_workflow=False)
    actor = frappe.session.user
    run = frappe.generate_hash(length=10)
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Document Form {run}")
    for user in (READER, REVIEWER_1, REVIEWER_2):
        frappe.share.add("Project", project, user, read=1)
    standalone = frappe.get_doc({
        "doctype": c.DOCUMENT, "title": f"DMS-LOCAL-DEMO standalone {run}", "only_me": 1,
        "party_type": "Project", "party_name": project,
    }).insert().name
    tag = frappe.get_doc({"doctype": "Document Tag", "tag_name": f"DMS Desk {run}", "is_active": 1}).insert().name
    note = frappe.get_doc({"doctype": "Note", "title": f"DMS Desk {run} reference",
                           "content": "DMS-LOCAL-DEMO", "public": 1}).insert().name
    try:
        frappe.set_user(AUTHOR)

        def draft(label, *, parent=None, mode=c.ARCHIVE):
            destination = {"document": parent} if parent else {
                "management_mode": mode, "company": COMPANY, "primary_doctype": "Project", "primary_name": project,
                "category": ARCHIVE_CATEGORY if mode == c.ARCHIVE else CONTROLLED_CATEGORY,
            }
            return ingest(title=f"DMS Desk {run} {label}", document_number=f"DESK-{label}-{run}",
                          filename=f"{label}.pdf", content=sample_pdf(), operation_id=frappe.generate_hash(length=24),
                          **destination)

        effective = draft("published")
        register_archive(effective.name, frappe.generate_hash(length=24))
        working = draft("draft", parent=effective.document)
        registration = draft("register")
        review = draft("approval", mode=c.CONTROLLED)
        rework = draft("rework", mode=c.CONTROLLED)
        for revision in (review, rework):
            request_review(revision.name, frappe.generate_hash(length=24))
        return {
            "project": project, "document": effective.document, "v1": effective.name, "v2": working.name,
            "title": effective.title, "draftTitle": working.title, "registerDocument": registration.document,
            "standalone": standalone, "tag": tag, "note": note, "reworkDocument": rework.document, "rework": rework.name,
            "registerRevision": registration.name, "reviewDocument": review.document, "reviewRevision": review.name,
        }
    finally:
        frappe.set_user(actor)

def seed_document_metadata_scenarios():
    """Install a console layout example scoped to two synthetic categories."""
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    from dinext_dms.document_fields import FIELD_RULES
    from dinext_dms.ingestion import ingest
    from dinext_dms.revisions import register_archive

    seed(with_workflow=False)
    actor = frappe.session.user
    run = frappe.generate_hash(length=8)
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Metadata {run}")
    names = [f"DMS-LOCAL-DEMO Metadata {mode} {run}" for mode in ("Show", "Hide")]
    condition = f"eval:{frappe.as_json(names)}.includes(doc.category)"
    create_custom_fields({c.DOCUMENT: [
        {"fieldname": "custom_dms_test_layout", "label": "Test Metadata", "fieldtype": "Tab Break",
         "insert_after": "description", "depends_on": condition},
        {"fieldname": "custom_dms_test_mode", "label": "Test Mode", "fieldtype": "Select",
         "insert_after": "custom_dms_test_layout", "options": "\nEditable\nLocked"},
        {"fieldname": "custom_dms_test_reference", "label": "Test Reference", "fieldtype": "Data",
         "insert_after": "custom_dms_test_mode", "hidden": 1,
         "depends_on": "custom_dms_test_mode",
         "mandatory_depends_on": "eval:doc.custom_dms_test_mode === 'Editable'",
         "read_only_depends_on": "fn:dms_test_reference_locked"},
    ]}, update=True)
    script = "DMS-LOCAL-DEMO metadata dependency"
    if not frappe.db.exists("Client Script", script):
        frappe.get_doc({
            "doctype": "Client Script", "name": script, "dt": c.DOCUMENT, "view": "Form", "enabled": 1,
            "script": "frappe.ui.form.on('Document', {dms_test_reference_locked: frm => frm.doc.custom_dms_test_mode === 'Locked'});",
        }).insert()
    try:
        result = {}
        for name, visibility in zip(names, ("Show", "Hide"), strict=True):
            frappe.set_user(actor)
            category = frappe.get_doc({
                "doctype": c.CATEGORY, "category_name": name, c.CATEGORY_MODE: c.ARCHIVE,
                FIELD_RULES: [{"fieldname": "custom_dms_test_reference", "visibility": visibility}],
            }).insert()
            frappe.set_user(AUTHOR)
            revision = ingest(
                filename="metadata-layout.txt", content=b"DMS-LOCAL-DEMO Document metadata",
                operation_id=frappe.generate_hash(length=24), title=name,
                company=COMPANY, category=category.name, management_mode=c.ARCHIVE,
                primary_doctype="Project", primary_name=project, field_values={"custom_dms_test_mode": "Locked"},
            )
            register_archive(revision.name, frappe.generate_hash(length=24))
            result[visibility.lower()] = {"document": revision.document, "revision": revision.name}
        return result
    finally:
        frappe.set_user(actor)
