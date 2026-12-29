"""Browser fixtures and scoped verification on the dedicated local Dinext site."""
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from unittest.mock import patch

import frappe
from frappe.sessions import Session, clear_sessions, delete_session
from frappe.utils import add_days, getdate, nowdate
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import submit_revision
from dinext_dms.tests.fixtures import AUTHOR, COMPANY, acceptance_site, acceptance_url, seed, seed_attachment_project
from dinext_dms.workflow_setup import _action, _ensure_workflow_records, next_selection_order


def make_project_participant(run, position, dms_roles):
    email = f"dms-release-{position.lower()}-{run}@example.test"
    user = frappe.get_doc({
        "doctype": "User",
        "email": email,
        "first_name": f"DMS Release {position} {run}",
        "language": "en",
        "user_type": "System User",
        "send_welcome_email": 0,
        "simultaneous_sessions": 2,
        "roles": [{"role": role} for role in [*dms_roles, "Projects User"]],
    }).insert()
    frappe.db.set_value("Notification Settings", email, "enable_email_notifications", 0)
    frappe.get_doc(doctype="User Permission", user=email, allow="Company", for_value=COMPANY).insert()
    return user


def make_fixture():
    if not frappe.db.exists("Company", COMPANY) or not frappe.db.exists("User", AUTHOR):
        seed(with_workflow=False)
    run = frappe.generate_hash(length=8)
    editor = make_project_participant(run, "Editor", [c.READER, c.EDITOR, c.REGISTRAR]).name
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Scheduled Release {run}", editor=editor, unique_name=True)
    category = frappe.get_doc({
        "doctype": c.CATEGORY,
        "category_name": f"DMS Acceptance Release {run}",
        c.CATEGORY_MODE: c.CONTROLLED,
        "roles_with_access": [{"role": c.READER}],
        "custom_dinext_full_roles": [{"role": c.READER}],
    }).insert().name
    reviewers = {}
    roles = {}
    for position in ("Legal", "Director"):
        role = f"DMS Acceptance {position} {run}"
        frappe.get_doc(doctype="Role", role_name=role, desk_access=1).insert()
        user = make_project_participant(run, position, [c.READER, role])
        email = user.name
        assert set(frappe.get_roles(email)) & set(c.ROLES) == {c.READER}, f"Unexpected roles for the {position} fixture"
        reviewers[position.lower()] = {"email": email, "label": user.full_name}
        roles[position] = role

    project_record = frappe.get_doc("Project", project)
    participants = [editor, *(reviewer["email"] for reviewer in reviewers.values())]
    existing = {row.user for row in project_record.users}
    for participant in participants:
        if participant not in existing:
            project_record.append("users", {"user": participant, "welcome_email_sent": 1})
    project_record.save()
    for participant in participants:
        frappe.get_doc(doctype="User Permission", user=participant, allow="Project", for_value=project).insert()
        frappe.share.add("Project", project, participant, read=1, write=int(participant == editor), notify=0)
        assert frappe.has_permission("Project", "read", doc=project_record, user=participant), (
            "Release participant cannot read its Project"
        )

    flows = {}
    try:
        frappe.set_user(editor)
        for key in ("release", "discard"):
            title = f"DMS-LOCAL-DEMO Effective Date {key} {run}"
            original = ingest(
                title=title,
                document_number=f"{key.upper()}-{run}",
                operation_id=frappe.generate_hash(length=25),
                filename=f"{key}-first.txt",
                content=f"Synthetic original for {key} {run}".encode(),
                company=COMPANY,
                category=category,
                primary_doctype="Project",
                primary_name=project,
            )
            submit_revision(original.name, frappe.generate_hash(length=25))
            assert frappe.db.get_value(c.DOCUMENT, original.document, c.EFFECTIVE) == original.name
            flows[key] = {"title": title, "document": original.document, "effective": original.name}
    finally:
        frappe.set_user("Administrator")

    states = {
        "legal": "Awaiting Legal Review",
        "director": "Awaiting Director Decision",
        "release": "Authorized for Release",
        "discard": "Authorized with Conditions",
    }
    actions = {
        "start": "Send to Legal",
        "legal": "Confirm Legal Review",
        "release": "Authorize Release",
        "discard": "Authorize with Conditions",
    }
    _ensure_workflow_records([c.DRAFT, *states.values()], actions.values())
    route_name = frappe.get_doc({
        "doctype": "Workflow",
        "workflow_name": f"DMS Acceptance Release {run}",
        "document_type": c.REVISION,
        "workflow_state_field": "workflow_state",
        "is_active": 1,
        "custom_selection_order": next_selection_order(),
        "custom_activation_condition": (
            f"doc.docstatus == 0 and doc.review_requested == 1 and doc.category == {category!r}"
        ),
        "send_email_alert": 0,
        "states": [
            {"state": c.DRAFT, "doc_status": "0", "allow_edit": c.EDITOR},
            {"state": states["legal"], "doc_status": "0", "allow_edit": roles["Legal"]},
            {"state": states["director"], "doc_status": "0", "allow_edit": roles["Director"]},
            *[
                {
                    "state": states[key], "doc_status": "0", "allow_edit": roles["Director"],
                    "update_field": "approval_outcome", "update_value": "Approved",
                }
                for key in ("release", "discard")
            ],
        ],
        "transitions": [
            _action(
                c.DRAFT, actions["start"], states["legal"], c.EDITOR,
                condition="doc.owner == frappe.session.user", allow_self_approval=1,
            ),
            _action(states["legal"], actions["legal"], states["director"], roles["Legal"]),
            *[
                _action(states["director"], actions[key], states[key], roles["Director"])
                for key in ("release", "discard")
            ],
        ],
    }).insert().name

    try:
        frappe.set_user(editor)
        for key, case in flows.items():
            draft = ingest(
                title=case["title"],
                document=case["document"],
                operation_id=frappe.generate_hash(length=25),
                filename=f"{key}-replacement.txt",
                content=f"Synthetic replacement for {key} {run}".encode(),
            )
            case["revision"] = draft.name
    finally:
        frappe.set_user("Administrator")
    return {
        "name": route_name,
        "project": project,
        "editor": editor,
        "reviewers": reviewers,
        "states": states,
        "actions": actions,
        "cases": flows,
        "date": add_days(nowdate(), 3),
    }


def close_tracked_sessions(sessions):
    for user, sid in sessions.items():
        if frappe.db.get_value("Sessions", {"sid": sid}, "user", order_by=None) == user:
            delete_session(sid=sid, user=user, reason="DMS release acceptance completed")
    frappe.db.commit()


def persist_manifest(path, manifest):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as private:
        scratch = Path(private.name)
        try:
            json.dump(manifest, private)
            private.flush()
            os.fsync(private.fileno())
            os.replace(scratch, path)
        finally:
            scratch.unlink(missing_ok=True)


def create_sessions(fixture, path, *, key="dmsScheduledRelease", users=None):
    frappe.local.request = Request(EnvironBuilder(path="/app", base_url=acceptance_url()).get_environ())
    frappe.local.form_dict = frappe._dict()
    frappe.local.request_ip = "127.0.0.1"
    if users is None:
        users = ["Administrator", fixture["editor"], *(row["email"] for row in fixture["reviewers"].values())]
    sessions = {}
    manifest = {key: fixture, "dmsSessions": sessions}
    expires = (datetime.now(timezone.utc) + timedelta(minutes=45)).isoformat()
    complete = False
    try:
        persist_manifest(path, manifest)
        for user in users:
            full_name, user_type = frappe.db.get_value("User", user, ("full_name", "user_type"))
            sessions[user] = Session(
                user=user, full_name=full_name, user_type=user_type, session_end=expires,
            ).sid
            persist_manifest(path, manifest)
        complete = True
    finally:
        if not complete:
            frappe.db.rollback()
            close_tracked_sessions(sessions)
            path.unlink(missing_ok=True)


def check_projection(case, user, is_open):
    tasks = frappe.get_all(
        "Workflow Task",
        filters={"reference_doctype": c.REVISION, "reference_name": case["revision"], "approver": user},
        pluck="name",
    )
    assert tasks, "The custom role did not receive a Workflow Task"
    action = frappe.db.exists("Workflow Action", {
        "reference_doctype": c.REVISION, "reference_name": case["revision"],
        "user": user, "status": "Open", "custom_workflow_task": ("in", tasks),
    })
    todo = frappe.db.exists("ToDo", {
        "reference_type": "Workflow Task", "reference_name": ("in", tasks),
        "allocated_to": user, "status": "Open",
    })
    assert bool(action) == bool(todo) == is_open, "Workflow Action and ToDo disagree with the expected assignment"


def publish(case, date):
    # Exercise the scheduler's per-revision operation with the fixture's due date.
    from dinext_dms.release import activate_revision

    assert frappe.db.get_value(c.REVISION, case["revision"], "publication_status") == "Awaiting Effective Date"
    with patch("dinext_dms.release.getdate", side_effect=lambda value=None: getdate(value or date)):
        assert activate_revision(case["revision"]), "The due synthetic revision did not activate"
    frappe.db.commit()


def main():
    command, state_file = sys.argv[1:3]
    state_file = Path(state_file)

    frappe.init(site=acceptance_site(), sites_path=".")
    frappe.connect()
    try:
        frappe.set_user("Administrator")
        assert frappe.conf.allow_tests, "Use a local test site"
        assert frappe.utils.get_site_url(frappe.local.site).rstrip("/") == acceptance_url()
        frappe.flags.suppress_workflow_mail = True
        frappe.flags.mute_emails = True
        if command == "seed":
            assert not state_file.exists(), "Use a fresh state file"
            fixture = make_fixture()
            frappe.db.commit()
            create_sessions(fixture, state_file)
        else:
            saved = json.loads(state_file.read_text())
            fixture = saved["dmsScheduledRelease"]
            if command == "projection":
                case, position, state = sys.argv[3:]
                check_projection(fixture["cases"][case], fixture["reviewers"][position]["email"], state == "open")
            elif command == "release":
                publish(fixture["cases"]["release"], fixture["date"])
            elif command == "end-sessions":
                for reviewer in fixture["reviewers"].values():
                    clear_sessions(user=reviewer["email"], force=True)
                close_tracked_sessions(saved["dmsSessions"])
                state_file.unlink()
            else:
                raise ValueError(command)
    finally:
        frappe.destroy()


if __name__ == "__main__":
    main()
