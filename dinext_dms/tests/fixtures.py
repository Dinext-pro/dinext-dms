"""Synthetic records for the local DMS acceptance site."""

from contextlib import contextmanager

import frappe
from dinext_common.workflow_approval import acting
from frappe.utils import getdate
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


def acceptance_site():
    """Use the main local test site or the isolated clean-install CI site."""
    import os

    site = os.environ.get("DINEXT_DMS_TEST_SITE", "localhost")
    if site != "localhost" and not (site == "ci.test" and os.environ.get("CI") == "true"):
        raise ValueError("Unrecognized DMS acceptance site")
    return site


def acceptance_url():
    import os

    port = int(os.environ.get("DINEXT_DMS_BROWSER_PORT", "8000"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid DMS acceptance port")
    return f"http://localhost:{port}"


def set_workflow_request(revision, field, value=1):
    from dinext_dms import console

    name = revision if isinstance(revision, str) else revision.name
    document, previous = frappe.db.get_value(c.REVISION, name, ["document", field])
    if previous != value:
        payload = console.get_revision_fields(document, name)
        console.edit_document(document, name, {field: value}, payload["stamp"])


def start_review(revision, request_id, expected_workflow=None, **options):
    from dinext_dms.approvals import request_review

    set_workflow_request(revision, c.REVIEW_REQUESTED)
    return request_review(revision, request_id, expected_workflow, **options)


@contextmanager
def workflow_vote_actor(approver, deputy):
    """Grant a synthetic deputy permission for the duration of a vote."""
    if "dinext_deputies" not in frappe.get_installed_apps():
        # Older Common supports synthetic switched sessions without Deputies.
        yield approver if hasattr(acting, "require_active_deputy") else deputy
        return

    today = getdate()
    grant = frappe.get_doc(
        doctype="User Delegate",
        delegator=approver,
        delegate=deputy,
        from_date=today,
        to_date=today,
    ).insert()
    try:
        yield deputy
    finally:
        frappe.db.delete(grant.doctype, {"name": grant.name})


def employee_gender():
    gender = frappe.db.get_value("Gender", {}, "name", order_by="name")
    if gender:
        return gender
    return frappe.get_doc(doctype="Gender", gender="Male").insert(ignore_if_duplicate=True).name


def _isolate_ci_workflow_users():
    import os

    if os.environ.get("CI") != "true" or not frappe.local.site.endswith(".test"):
        return
    # ERPNext's generic test account has the DMS Workflow roles.
    # The DMS scenarios exercise the default role-based quorum with their own users.
    account = "test@erpnext.com"
    roles = {"parenttype": "User", "parent": account, "role": ("in", [c.APPROVER, c.ACKNOWLEDGER])}
    if frappe.db.exists("Has Role", roles):
        frappe.db.delete("Has Role", roles)
        frappe.clear_cache(user=account)


def seed(password=None, *, with_workflow=True):
    if not frappe.conf.allow_tests:
        frappe.throw(frappe._("Use a dedicated test site."), frappe.PermissionError)
    frappe.only_for("System Manager")
    _isolate_ci_workflow_users()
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
                    "custom_dinext_full_roles": [{"role": c.READER}],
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


def seed_attachment_project(title="DMS Acceptance Attachment Source", *, editor=AUTHOR, unique_name=False):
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
        # A queued Frappe cleanup can still refer to a previous synthetic project's series number.
        explicit_name = None
        if unique_name or project.meta.autoname.lower() == "prompt":
            explicit_name = "DMS-" + frappe.generate_hash(length=12)
        name = project.insert(set_name=explicit_name).name
    frappe.share.add("Project", name, editor, read=1, write=1)
    return name



def seed_workflow_diagram_scenario():
    """Create a synthetic revision with an optional approval step."""
    from dinext_dms.ingestion import ingest

    seed(with_workflow=False)
    run = frappe.generate_hash(length=12)
    title = f"DMS Acceptance Workflow Diagram {run}"
    project = seed_attachment_project(title, unique_name=True)
    for user in (REVIEWER_1, REVIEWER_2):
        frappe.share.add("Project", project, user, read=1, notify=0)
    category = frappe.get_doc({
        "doctype": c.CATEGORY,
        "category_name": title,
        "roles_with_access": [{"role": c.READER}],
        "custom_dinext_full_roles": [{"role": c.READER}],
    }).insert().name
    workflow = create_ui_escalation_workflow(category, name=title)

    actor = frappe.session.user
    try:
        frappe.set_user(AUTHOR)
        draft = ingest(
            title=title,
            filename="workflow-diagram.txt",
            content=b"Synthetic document for the DMS workflow diagram",
            operation_id=frappe.generate_hash(length=25),
            company=COMPANY,
            category=category,
            primary_doctype="Project",
            primary_name=project,
        )
        revision = start_review(draft.name, frappe.generate_hash(length=25), expected_workflow=workflow)
        return {"document": revision.document, "revision": revision.name, "reviewer": REVIEWER_1}
    finally:
        frappe.set_user(actor)


def first_free_revision_workflow_order():
    orders = set(frappe.get_all("Workflow", filters={"document_type": c.REVISION}, pluck="custom_selection_order"))
    return next(order for order in range(1, len(orders) + 2) if order not in orders)


def create_configured_acknowledgment(name, category, role, selection_order, done):
    from dinext_dms.workflow_setup import _ensure_workflow_records

    ready, reading, training = "Notice prepared", "Read the policy", "Confirm training"
    start, confirm, finish = "Issue notices", "Record reading", "Record training"
    _ensure_workflow_records((ready, reading, training, done), (start, confirm, finish))
    return frappe.get_doc({
        "doctype": "Workflow", "workflow_name": name, "document_type": c.REVISION,
        "is_active": 1, "workflow_state_field": c.ACK_STATE, "custom_selection_order": selection_order,
        "custom_activation_condition": (
            f"doc.docstatus == 1 and doc.publication_status == {c.EFFECTIVE_STATUS!r} "
            f"and doc.category == {category!r} and doc.{c.ACK_STATE} != {done!r}"
        ),
        "states": [
            {"state": state, "doc_status": "1", "allow_edit": c.EDITOR if state == ready else role,
             "is_optional_state": int(state == ready), "send_email": int(state in (reading, training))}
            for state in (ready, reading, training, done)
        ],
        "transitions": [
            _action(ready, start, reading, c.EDITOR, allow_self_approval=1),
            _action(reading, confirm, training, role, allow_self_approval=1,
                    custom_parallel_approval_policy="All", custom_comment_is_required=1),
            _action(training, finish, done, role, condition=f"frappe.session.user == {READER!r}"),
        ],
    }).insert()


def seed_primary_access_category():
    """Limit the acknowledgment scenario to the enrolled fixture users."""
    frappe.only_for("System Manager")
    identity = frappe.generate_hash(length=10)
    role = frappe.get_doc(doctype="Role", role_name=f"DMS Primary Access {identity}").insert().name
    category = frappe.get_doc({
        "doctype": c.CATEGORY,
        "category_name": f"DMS Primary Access {identity}",
        "roles_with_access": [{"role": role}],
        "custom_dinext_full_roles": [{"role": role}],
    }).insert().name
    frappe.get_doc("User", AUTHOR).add_roles(role)
    frappe.get_doc("User", READER).add_roles(role, c.ACKNOWLEDGER)
    return category


def seed_primary_context_access():
    """Prepare a submitted document whose primary Project is private to the editor."""
    from frappe.utils import cint

    from dinext_dms.access import check_target
    from dinext_dms.ingestion import ingest
    from dinext_dms.revisions import submit_revision

    seed(with_workflow=False)
    token = frappe.generate_hash(length=10)
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Primary Access {token}")
    category = seed_primary_access_category()
    initial = cint(frappe.get_cached_doc(c.SETTINGS).get(c.ALLOW_WITHOUT_PRIMARY_READ))
    assert check_target("Project", project, user=READER) is None
    previous = frappe.session.user
    try:
        frappe.set_user(AUTHOR)
        revision = ingest(
            title=f"DMS-LOCAL-DEMO Independent Access {token}", filename="primary-access.txt",
            content=b"Synthetic document for independent DMS access",
            operation_id=frappe.generate_hash(length=24), category=category, company=COMPANY,
            primary_doctype="Project", primary_name=project,
        )
        submit_revision(revision.name, frappe.generate_hash(length=24))
        set_workflow_request(revision, c.ACK_REQUESTED)
    finally:
        frappe.set_user(previous)
    return {
        "document": revision.document, "revision": revision.name, "project": project,
        "editor": AUTHOR, "reader": READER, "initial": initial,
    }


def seed_configured_acknowledgment(password=None, *, publish_successor=False):
    """Seed a two-stage acknowledgment for the console scenario."""
    from dinext_common.workflow_approval.api import apply_workflow

    from dinext_dms.api import submit_revision
    from dinext_dms.ingestion import ingest

    seed(password, with_workflow=False)
    run = frappe.generate_hash(length=12)
    project = seed_attachment_project("DMS-LOCAL-DEMO Configured Notice " + run)
    category = "DMS-LOCAL-DEMO Configured Notices " + run
    role = "DMS-LOCAL-DEMO Notice Recipient"
    frappe.get_doc({"doctype": c.CATEGORY, "category_name": category,
                    "roles_with_access": [{"role": c.READER}],
                    "custom_dinext_full_roles": [{"role": c.READER}]}).insert()
    if not frappe.db.exists("Role", role):
        frappe.get_doc({"doctype": "Role", "role_name": role}).insert()
    for user in (READER, REVIEWER_1):
        frappe.share.add("Project", project, user, read=1)
        if role not in frappe.get_roles(user):
            frappe.get_doc("User", user).add_roles(role)
    workflow = create_configured_acknowledgment(
        category + " (acknowledgment)", category, role, first_free_revision_workflow_order(), "Receipt filed",
    ).name
    previous = frappe.session.user
    try:
        frappe.set_user(AUTHOR)
        revision = ingest(
            title="DMS-LOCAL-DEMO Configured Notice " + run, document_number="NOTICE-" + run,
            operation_id=frappe.generate_hash(length=25), filename="notice.txt", content=b"Local notice",
            company=COMPANY, category=category, primary_doctype="Project", primary_name=project,
        )
        submit_revision(revision.name, frappe.generate_hash(length=25))
        fixture = {"document": revision.document, "revision": revision.name, "title": revision.title}
        if publish_successor:
            started = apply_workflow(
                {"doctype": c.REVISION, "name": revision.name}, "Issue notices",
                request_id=frappe.generate_hash(length=25), workflow=workflow,
            )
            assert started["transitioned"]
            successor = ingest(
                document=revision.document,
                title=revision.title,
                filename="notice-2.txt",
                content=b"Synthetic acknowledgment successor",
                operation_id=frappe.generate_hash(length=25),
            )
            submit_revision(successor.name, frappe.generate_hash(length=25))
            fixture["successor"] = successor.name
        return fixture
    finally:
        frappe.set_user(previous)


def seed_custom_form_target(document, name):
    """Link a synthetic document to an installed custom form for browser acceptance."""
    from unittest.mock import patch

    from dinext_dms import api, link_rules

    frappe.get_doc({
        "doctype": "DocType", "name": name, "module": "Dinext DMS", "custom": 1, "issingle": 1,
        "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
        "permissions": [{"role": "System Manager", "read": 1, "write": 1}],
    }).insert()
    target = frappe.get_single(name)
    target.title = "Synthetic custom linked record"
    target.save()
    # Build a historical link without changing the site's creation allowlist.
    with patch.object(link_rules, "allowed_link_doctypes", return_value={name}):
        api.link(document, name, name)


def seed_revision_workflow_scenarios(password=None):
    """Create isolated pending revisions for the approval and acknowledgment Cypress scenarios."""
    from dinext_common.workflow_approval.api import vote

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

    def draft(prefix, document=None, *, acknowledgment=False):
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
        if acknowledgment:
            set_workflow_request(result, c.ACK_REQUESTED)
        return start_review(result.name, frappe.generate_hash(length=25))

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
        set_workflow_request(direct, c.ACK_REQUESTED)
        first = draft("ack-v1")
        approve(first)
        second = draft("ack-v2", first.document)
        approve(second)
        acknowledged = draft("ack-superseded", acknowledgment=True)
        approve(acknowledged)
        successor = draft("ack-successor", acknowledged.document, acknowledgment=True)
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
            "ackDocument": acknowledged.document, "ackV1": acknowledged.name, "ackV2": successor.name,
            "ackTitle": successor.title,
        }
    finally:
        frappe.set_user(actor)


def seed_revision_exit_scenarios(password=None):
    """Create isolated sidebar withdrawal, discard, and status fixtures."""
    from dinext_common.workflow_approval.api import vote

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
        "custom_dinext_full_roles": [{"role": c.READER}],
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
        reviewed = start_review(initial.name, frappe.generate_hash(length=25))
        for user in (REVIEWER_1, REVIEWER_2):
            frappe.set_user(user)
            task = frappe.db.get_value(
                "Workflow Task",
                {"reference_doctype": c.REVISION, "reference_name": reviewed.name, "approver": user, "status": "Working"},
                "name",
            )
            vote(task, action=c.APPROVE_ACTION, request_id=frappe.generate_hash(length=25))
        working = draft("Recall in Workflow", category_name=category, document=initial.document)
        start_review(working.name, frappe.generate_hash(length=25))
        archive = draft("Archive effective", category_name=ARCHIVE_CATEGORY)
        register_archive(archive.name, frappe.generate_hash(length=25))
        discard = draft("Discard draft", category_name=ARCHIVE_CATEGORY, document=archive.document)
        return {
            "author": AUTHOR, "reviewer": REVIEWER_1, "query": run, "withdrawAction": withdraw_action,
            "withdrawal": {
                "document": initial.document, "effective": initial.name, "revision": working.name,
                "title": initial.title, "workingTitle": working.title,
            },
            "discard": {"document": archive.document, "effective": archive.name, "revision": discard.name},
            "standalone": standalone,
        }
    finally:
        frappe.set_user(actor)


def seed_document_form_scenarios():
    """Create a visible PDF, a private successor and a separate controlled revision for UI tests."""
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
            start_review(revision.name, frappe.generate_hash(length=24))
        return {
            "project": project, "document": effective.document, "v1": effective.name, "v2": working.name,
            "title": effective.title, "draftTitle": working.title, "registerDocument": registration.document,
            "standalone": standalone, "tag": tag, "note": note, "reworkDocument": rework.document, "rework": rework.name,
            "registerRevision": registration.name, "reviewDocument": review.document, "reviewRevision": review.name,
        }
    finally:
        frappe.set_user(actor)


def seed_revision_author_scenario():
    """Create a synthetic project with revisions by two different users."""
    from dinext_dms.access import permission_user
    from dinext_dms.ingestion import ingest
    from dinext_dms.revisions import register_archive

    seed(with_workflow=False)
    run = frappe.generate_hash(length=8)
    author = f"dms-author.{run}@example.test"
    alternate = f"dms-author-draft.{run}@example.test"
    for email, last_name in ((author, f"Север{run}"), (alternate, f"Юг{run}")):
        frappe.get_doc({
            "doctype": "User", "email": email, "first_name": "Алина", "middle_name": "Игоревна",
            "last_name": last_name, "user_type": "System User", "language": "en", "send_welcome_email": 0,
            "roles": [{"role": role} for role in (c.READER, c.EDITOR, c.REGISTRAR, "Projects User")],
        }).insert()
        frappe.get_doc(doctype="User Permission", user=email, allow="Company", for_value=COMPANY).insert()

    full_name = frappe.db.get_value("User", author, "full_name")
    frappe.db.set_value("User", alternate, "full_name", "")
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Revision Author {run}", editor=author, unique_name=True)
    frappe.share.add("Project", project, alternate, read=1, write=1, notify=0)
    frappe.share.add("Project", project, READER, read=1, notify=0)

    title = f"DMS-LOCAL-DEMO Revision Author {run}"
    with permission_user(author):
        effective = ingest(
            title=title, filename="published.txt", content=b"Synthetic published file",
            company=COMPANY, category=ARCHIVE_CATEGORY, management_mode=c.ARCHIVE,
            primary_doctype="Project", primary_name=project, operation_id=frappe.generate_hash(length=24),
        )
        register_archive(effective.name, frappe.generate_hash(length=24))

    with permission_user(alternate):
        working = ingest(
            title=title, filename="working.txt", content=b"Synthetic working file",
            document=effective.document, operation_id=frappe.generate_hash(length=24),
        )

    return {
        "document": effective.document, "effective": effective.name, "working": working.name,
        "project": project, "title": title, "fullName": full_name, "author": author,
        "alternate": alternate, "reader": READER, "category": ARCHIVE_CATEGORY,
    }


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
    line_type = "DMS Test Metadata Line"
    if not frappe.db.exists("DocType", line_type):
        frappe.get_doc({
            "doctype": "DocType", "name": line_type, "module": "Custom", "custom": 1, "istable": 1, "editable_grid": 1,
            "fields": [
                {"fieldname": "item", "label": "Item", "fieldtype": "Data", "in_list_view": 1},
                {"fieldname": "quantity", "label": "Quantity", "fieldtype": "Int", "in_list_view": 1},
                {"fieldname": "amount", "label": "Amount", "fieldtype": "Int", "read_only": 1,
                 "default": "8", "in_list_view": 1},
            ],
        }).insert()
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
        {"fieldname": "custom_dms_test_lines", "label": "Test Lines", "fieldtype": "Table", "hidden": 1,
         "insert_after": "custom_dms_test_reference", "options": line_type},
    ]}, update=True)
    validator = "dms_test_reference_locked"
    if not frappe.db.exists("Server Script", validator):
        frappe.get_doc({
            "doctype": "Server Script", "name": validator, "script_type": "DocType Event", "reference_doctype": c.DOCUMENT,
            "doctype_event": "Before Save",
            "script": "before = doc.get_doc_before_save()\n"
                      "original = before.custom_dms_test_reference if before else None\n"
                      "if doc.custom_dms_test_mode == 'Locked' and (doc.custom_dms_test_reference or '') != (original or ''):\n"
                      "    frappe.throw('The test reference is locked.')",
        }).insert()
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
                "roles_with_access": [{"role": c.READER}], "custom_dinext_full_roles": [{"role": c.READER}],
                FIELD_RULES: [{"fieldname": field, "visibility": visibility}
                              for field in ("custom_dms_test_reference", "custom_dms_test_lines")],
            }).insert()
            frappe.set_user(AUTHOR)
            revision = ingest(
                filename="metadata-layout.txt", content=b"DMS-LOCAL-DEMO Document metadata",
                operation_id=frappe.generate_hash(length=24), title=name,
                company=COMPANY, category=category.name, management_mode=c.ARCHIVE,
                primary_doctype="Project", primary_name=project, field_values={"custom_dms_test_mode": "Locked"},
            )
            register_archive(revision.name, frappe.generate_hash(length=24))
            result[visibility.lower()] = {
                "document": revision.document, "revision": revision.name, "category": category.name, "project": project,
            }
            if visibility == "Show":
                grid = ingest(
                    filename="metadata-lines.txt", content=b"DMS-LOCAL-DEMO editable lines",
                    operation_id=frappe.generate_hash(length=24), title=name + " Lines", company=COMPANY,
                    category=category.name, primary_doctype="Project", primary_name=project,
                    field_values={"custom_dms_test_lines": [{"item": "First", "quantity": 2},
                                                          {"item": "Second", "quantity": 3}]},
                )
                register_archive(grid.name, frappe.generate_hash(length=24))
                result["grid"] = {"document": grid.document, "revision": grid.name}
        return result
    finally:
        frappe.set_user(actor)


def seed_workflow_request_cards():
    """Provide the three configurable Workflow paths for browser verification."""
    from dinext_dms.ingestion import ingest
    from dinext_dms.revisions import submit_revision
    from dinext_dms.workflow_setup import INDEPENDENT_ACKNOWLEDGMENT, _ensure_workflow_records

    actor = frappe.session.user
    seed(with_workflow=False)
    run = frappe.generate_hash(length=10)

    def category(title, mode):
        return frappe.get_doc({
            "doctype": c.CATEGORY,
            "category_name": f"DMS Workflow {title} {run}",
            c.APPROVAL_SELECTION_POLICY: mode,
            "roles_with_access": [{"role": c.READER}],
            "custom_dinext_full_roles": [{"role": c.READER}],
        }).insert().name

    role = category("Role", "Disabled")
    assigned = category("Selected", "Enabled")
    acknowledgment = category("Notices", "Disabled")
    workflow = frappe.get_doc("Workflow", create_controlled_workflow(
        f"DMS Workflow Card {run}", category=role, selection_order=next_selection_order(),
    ))
    action = f"DMS Request Review {run}"
    _ensure_workflow_records((), (action,))
    start = next(row for row in workflow.transitions if row.state == workflow.states[0].state)
    start.action = action
    start.custom_comment_is_required = 1
    for transition in workflow.transitions:
        if transition.allowed == c.APPROVER:
            transition.condition = f"frappe.session.user == {REVIEWER_1!r}"
    workflow.save()

    notice = frappe.copy_doc(frappe.get_doc("Workflow", INDEPENDENT_ACKNOWLEDGMENT))
    notice.workflow_name = f"DMS Workflow Card Notice {run}"
    notice.custom_selection_order = first_free_revision_workflow_order()
    notice.custom_activation_condition = (
        f"doc.ack_requested == 1 and doc.docstatus == 1 and doc.publication_status == {c.EFFECTIVE_STATUS!r}"
        f" and doc.category == {acknowledgment!r} and doc.acknowledgment_state != {c.ACK_COMPLETED!r}"
    )
    for transition in notice.transitions:
        participant = REVIEWER_1 if transition.allowed == c.ACKNOWLEDGER else AUTHOR
        transition.condition = f"frappe.session.user == {participant!r}"
    notice.insert()

    reviewer = frappe.get_doc("User", REVIEWER_1)
    if not any(row.role == c.ACKNOWLEDGER for row in reviewer.roles):
        reviewer.add_roles(c.ACKNOWLEDGER)

    def draft(category_name):
        return ingest(
            title=category_name, filename="workflow-card.txt", content=b"Synthetic Workflow card",
            operation_id=frappe.generate_hash(length=25), company=COMPANY, category=category_name,
        )

    frappe.set_user(AUTHOR)
    try:
        first = draft(role)
        second = draft(assigned)
        third = draft(acknowledgment)
        race = draft(role)
        submit_revision(third.name, frappe.generate_hash(length=25))
    finally:
        frappe.set_user(actor)
    return {
        "role": {"document": first.document, "revision": first.name, "action": action},
        "race": {"document": race.document, "revision": race.name},
        "assigned": {"document": second.document, "revision": second.name},
        "acknowledgment": {"document": third.document, "revision": third.name},
        "editor": AUTHOR,
        "reviewer": REVIEWER_1,
        "reader": READER,
    }
