"""Create and remove the synthetic DMS assignments from the local Cypress run."""

import json
import sys
from pathlib import Path

import frappe
from frappe.model.delete_doc import delete_dynamic_links
from frappe.sessions import clear_sessions
from frappe.utils import add_days, nowdate

from dinext_dms import constants as c
from dinext_dms.access import document_allowed
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import submit_revision
from dinext_dms.storage import remove_blob
from dinext_dms.tests.fixtures import COMPANY, employee_gender, seed_attachment_project
from dinext_dms.tests.release_browser import close_tracked_sessions, create_sessions, persist_manifest
from dinext_dms.workflow_setup import create_approval_workflow, next_selection_order

FIXTURE_KEY = "dmsAssignedApprovers"
PREFIX = "DMS-LOCAL-DEMO Assigned Approvers"


def make_user(run, name, roles, *, company_access=True):
    email = f"dms-assigned-{run}-{name}@example.test"
    frappe.get_doc({
        "doctype": "User",
        "email": email,
        "first_name": f"DMS Assignment {name.title()} {run}",
        "language": "en",
        "user_type": "System User",
        "send_welcome_email": 0,
        "simultaneous_sessions": 2,
        "roles": [{"role": role} for role in roles],
    }).insert()
    frappe.db.set_value("Notification Settings", email, "enable_email_notifications", 0)
    if company_access:
        frappe.get_doc(doctype="User Permission", user=email, allow="Company", for_value=COMPANY).insert()
    return email


def make_group(name, users):
    return frappe.get_doc({
        "doctype": "User Group",
        "user_group_members": [{"user": user} for user in users],
    }).insert(set_name=name).name


def make_case(run, name, category, project, fields):
    title = f"{PREFIX} {name} {run}"
    original = ingest(
        title=title,
        document_number=f"ASG-{name.upper()}-{run}",
        operation_id=frappe.generate_hash(length=25),
        filename=f"{name}-original.txt",
        content=title.encode(),
        company=COMPANY,
        category=category,
        primary_doctype="Project",
        primary_name=project,
    )
    submit_revision(original.name, frappe.generate_hash(length=25))
    draft = ingest(
        title=title,
        document=original.document,
        operation_id=frappe.generate_hash(length=25),
        filename=f"{name}-revision.txt",
        content=f"{title}, second revision".encode(),
        field_values=fields,
    )
    return {"title": title, "document": original.document, "effective": original.name, "revision": draft.name}


def make_fixture():
    assert frappe.db.exists("Company", COMPANY), "Seed the shared synthetic DMS acceptance company first"
    run = frappe.generate_hash(length=8).lower()
    editor_roles = [c.READER, c.EDITOR, c.REGISTRAR, "Projects User"]
    group_select_roles = {
        row.role for row in frappe.get_meta("User Group").permissions if row.get("read") or row.get("select")
    }
    if not group_select_roles.intersection([*editor_roles, "Desk User", "All"]) and "Dinext_MDM_Group" in group_select_roles:
        editor_roles.append("Dinext_MDM_Group")
    editor = make_user(run, "editor", editor_roles)
    readers = {
        name: make_user(run, name, [c.READER])
        for name in ("direct", "group", "department", "unselected")
    }
    readers["legacy"] = make_user(run, "legacy", [c.READER, c.APPROVER])
    inaccessible_user = make_user(run, "inaccessible", ["Prepared Report User"], company_access=False)
    assert frappe.db.get_value("User", inaccessible_user, ["enabled", "user_type"]) == (1, "System User")
    today = nowdate()
    delegation = None
    impersonator = "Administrator"
    if "dinext_deputies" in frappe.get_installed_apps():
        impersonator = readers["unselected"]
        delegation = frappe.get_doc(
            doctype="User Delegate", delegator=readers["group"], delegate=impersonator,
            from_date=today, to_date=today,
        ).insert().name
    project_title = f"{PREFIX} {run}"
    project = seed_attachment_project(project_title, editor=editor, unique_name=True)
    for user in readers.values():
        frappe.share.add("Project", project, user, read=1, notify=0)

    departments = {
        key: frappe.get_doc(
            doctype="Department", company=COMPANY, department_name=f"DMS Assignment {key} {run}",
        ).insert().name
        for key in ("selected", "removed")
    }
    gender = employee_gender()
    employees = [
        frappe.get_doc(
            doctype="Employee", company=COMPANY, status="Active", user_id=readers[name],
            department=departments[key], first_name=f"DMS Assignment {name} {run}",
            gender=gender, date_of_birth="1990-01-01", date_of_joining="2025-01-01",
            create_user_permission=0,
        ).insert().name
        for name, key in (("direct", "selected"), ("department", "selected"), ("unselected", "removed"))
    ]
    group = make_group(f"DMS Assignment {run}", [readers[name] for name in ("direct", "group")])
    removed_group = make_group(f"DMS Assignment Removed {run}", [readers["unselected"]])

    categories = {
        case: frappe.get_doc({
            "doctype": c.CATEGORY,
            "category_name": f"DMS Assignment {case} {run}",
            c.CATEGORY_MODE: c.CONTROLLED,
            c.APPROVAL_SELECTION_POLICY: "Enabled",
            "roles_with_access": [{"role": c.READER}],
            "custom_dinext_full_roles": [{"role": c.READER}],
        }).insert().name
        for case in ("enabled", "disabled")
    }
    cases = {}
    try:
        frappe.set_user(editor)
        for case in ("approve", "reject", "disabled", "empty", "inaccessible", "feedback", "closed",
                     "lostVoteResponse", "lostStatusResponse"):
            policy = case if case == "disabled" else "enabled"
            fields = None
            if case in ("disabled", "lostVoteResponse", "lostStatusResponse"):
                fields = {c.APPROVAL_USERS: [{"user": readers["direct"]}]}
            cases[case] = make_case(run, case, categories[policy], project, fields)
    finally:
        frappe.set_user("Administrator")

    assert not document_allowed(frappe.get_doc(c.DOCUMENT, cases["inaccessible"]["document"]), inaccessible_user)
    frappe.get_doc(c.CATEGORY, categories["disabled"]).update({
        c.APPROVAL_SELECTION_POLICY: "Disabled",
    }).save()
    workflow = create_approval_workflow(
        f"DMS Assignment Fallback {run}", category=categories["enabled"], selection_order=next_selection_order(),
    )
    optional_comment_route = frappe.get_doc("Workflow", workflow)
    for transition in optional_comment_route.transitions:
        if transition.action == c.REJECT_ACTION:
            transition.custom_comment_is_required = 0
    optional_comment_route.save()
    return {
        "editor": editor,
        "readers": readers,
        "inaccessibleUser": inaccessible_user,
        "project": project,
        "projectTitle": project_title,
        "group": group,
        "removedGroup": removed_group,
        "department": departments["selected"],
        "removedDepartment": departments["removed"],
        "delegation": delegation,
        "impersonator": impersonator,
        "delegatorLabel": frappe.db.get_value("User", readers["group"], "full_name"),
        "employees": employees,
        "cases": cases,
        "categories": categories,
        "fallbackWorkflow": workflow,
        "effectiveDate": add_days(nowdate(), 3),
    }


def delete_records(doctype, names, *, sealed=False):
    for name in names:
        frappe.delete_doc(doctype, name, force=True, for_reload=sealed, delete_permanently=True)
        if sealed:
            delete_dynamic_links(doctype, name)


def clear_case(case, fixture):
    document = case["document"]
    parent = frappe.db.get_value(
        c.DOCUMENT, document, [c.OWNER_FIELD, c.TARGET_DOCTYPE, c.TARGET_NAME, "owner", "title"], as_dict=True,
    )
    if not parent:
        return
    assert parent.get(c.OWNER_FIELD) == c.PROVIDER and parent.get(c.TARGET_DOCTYPE) == "Project"
    assert parent.get(c.TARGET_NAME) == fixture["project"] and parent.owner == fixture["editor"]
    assert parent.title == case["title"] and parent.title.startswith(PREFIX)

    versions = frappe.get_all(
        c.VERSION, filters={"parent": document, "parenttype": c.DOCUMENT, "parentfield": c.VERSIONS_FIELD},
        fields=["name", f"{c.VERSION_SHA256} as file_checksum", "preview_checksum"],
    )
    revisions = frappe.get_all(c.REVISION, filters={"document": document}, pluck="name")
    for doctype, keys in ((c.DOCUMENT, (document,)), (c.REVISION, revisions)):
        if not keys:
            continue
        references = {"reference_doctype": doctype, "reference_name": ("in", keys)}
        tasks = frappe.get_all("Workflow Task", filters=references, pluck="name")
        if tasks:
            frappe.db.delete("ToDo", {"reference_type": "Workflow Task", "reference_name": ("in", tasks)})
            delete_records("Workflow Task", tasks, sealed=True)
        for artifact in ("Workflow Action", "Workflow Document Context", "Workflow Process"):
            frappe.db.delete(artifact, references)

    delete_records(c.REFERENCE, frappe.get_all(c.REFERENCE, filters={"document": document}, pluck="name"), sealed=True)
    frappe.db.delete(c.VERSION, {"parent": document, "parenttype": c.DOCUMENT, "parentfield": c.VERSIONS_FIELD})
    delete_records(c.REVISION, revisions, sealed=True)
    delete_records(c.DOCUMENT, [document], sealed=True)
    for row in versions:
        frappe.db.after_commit.add(lambda row=row: remove_blob(row.name, "original", row.file_checksum))
        if row.preview_checksum:
            frappe.db.after_commit.add(lambda row=row: remove_blob(row.name, "preview", row.preview_checksum))


def verify_delegated_vote(records_file):
    fixture = json.loads(records_file.read_text())
    readers = fixture["readers"]
    tasks = frappe.get_all(
        "Workflow Task",
        filters={
            "reference_doctype": c.REVISION,
            "reference_name": fixture["cases"]["approve"]["revision"],
            "workflow_state": c.PENDING,
            "approver": readers["group"],
        },
        fields=["status", "performed_by", "performed_as"],
    )
    assert len(tasks) == 1, "Expected one assignment for the group approver"
    task = tasks[0]
    assert (task.status, task.performed_by, task.performed_as) == (
        "Completed", fixture["impersonator"], readers["group"],
    ), "The vote did not retain both identities"


def verify_no_review_tasks(records_file):
    fixture = json.loads(records_file.read_text())
    reference = {
        "reference_doctype": c.REVISION,
        "reference_name": fixture["cases"]["inaccessible"]["revision"],
    }
    tasks = frappe.get_all("Workflow Task", filters=reference, fields=["status", "workflow_state"])
    assert tasks and all((row.status, row.workflow_state) == ("Working", c.DRAFT) for row in tasks), (
        "Blocked review must keep only its prepared start tasks"
    )


def cleanup(records_file, sessions_file):
    fixture = json.loads(records_file.read_text())
    users = [fixture["editor"], *fixture["readers"].values(), fixture["inaccessibleUser"]]
    assert all(user.startswith("dms-assigned-") and user.endswith("@example.test") for user in users)
    for user in users:
        if frappe.db.exists("User", user):
            clear_sessions(user=user, force=True)
    if sessions_file.exists():
        close_tracked_sessions(json.loads(sessions_file.read_text())["dmsSessions"])
        sessions_file.unlink()
    else:
        frappe.db.commit()

    project_title = frappe.db.get_value("Project", fixture["project"], "project_name")
    assert not project_title or (project_title == fixture["projectTitle"] and project_title.startswith(PREFIX))
    for case in fixture["cases"].values():
        clear_case(case, fixture)
    frappe.db.delete("Workflow Request Receipt", {"initiator": ("in", users)})
    frappe.db.delete("Notification Log", {"for_user": ("in", users)})
    frappe.db.delete("Activity Log", {"user": ("in", users), "operation": "Impersonate"})
    delete_records("Workflow", [fixture["fallbackWorkflow"]])
    delete_records(c.CATEGORY, fixture["categories"].values())
    if fixture["delegation"]:
        delete_records("User Delegate", [fixture["delegation"]])
    delete_records("User Group", [fixture["group"], fixture["removedGroup"]])
    delete_records("Employee", fixture["employees"])
    delete_records("Department", [fixture["department"], fixture["removedDepartment"]])
    delete_records("Project", [fixture["project"]])
    delete_records("User", users)
    frappe.db.commit()
    records_file.unlink()


def main():
    action, state_directory = sys.argv[1:]
    records_file = Path(state_directory) / "records.json"
    sessions_file = records_file.with_name("fixture.json")
    if action == "cleanup" and not records_file.exists():
        return
    from dinext_dms.tests.fixtures import acceptance_site, acceptance_url

    frappe.init(site=acceptance_site(), sites_path=".")
    frappe.connect()
    try:
        frappe.set_user("Administrator")
        assert frappe.conf.allow_tests, "Use a local test site"
        assert frappe.utils.get_site_url(frappe.local.site).rstrip("/") == acceptance_url()
        frappe.flags.suppress_workflow_mail = True
        frappe.flags.mute_emails = True
        if action == "seed":
            assert not records_file.exists() and not sessions_file.exists(), "Use a fresh state directory"
            fixture = make_fixture()
            persist_manifest(records_file, fixture)
            frappe.db.commit()
            users = list(dict.fromkeys([fixture["editor"], *fixture["readers"].values(), fixture["impersonator"]]))
            create_sessions(fixture, sessions_file, key=FIXTURE_KEY, users=users)
        elif action == "verify-delegated-vote":
            verify_delegated_vote(records_file)
        elif action == "verify-no-review-tasks":
            verify_no_review_tasks(records_file)
        elif action == "cleanup":
            cleanup(records_file, sessions_file)
        else:
            raise ValueError(action)
    except BaseException:
        frappe.db.rollback()
        raise
    finally:
        frappe.destroy()


if __name__ == "__main__":
    main()
