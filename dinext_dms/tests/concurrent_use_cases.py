"""Multi-connection contracts for DMS approval, guest links and File ingestion.

Run with bench --site localhost execute dinext_dms.tests.concurrent_use_cases.run.
The case adds records only to synthetic projects and revokes its guest link on exit.
"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.auth import CookieManager
from frappe.utils.file_manager import save_file
from werkzeug.wrappers import Request
from document_management.frappe_document_management.utils.document_sharing import (
    SHARE_VIEWER_COOKIE,
    download_shared_document,
)

from dinext_dms import attachments, constants as c, sharing
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import submit_revision
from dinext_dms.tests import recovery_case
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, REVIEWER_1, REVIEWER_2, acceptance_site, seed_attachment_project


def compete(users, operation):
    site, sites = frappe.local.site, frappe.local.sites_path
    ready = Barrier(len(users), timeout=40)

    def execute(user):
        frappe.init(site=site, sites_path=sites)
        frappe.connect()
        try:
            frappe.set_user(user)
            frappe.flags.mute_emails = True
            frappe.flags.suppress_workflow_mail = True
            connection = frappe.db.sql("select connection_id()")[0][0]
            ready.wait()
            result = operation(user)
            frappe.db.commit()
            return connection, result
        except Exception:
            frappe.db.rollback()
            raise
        finally:
            frappe.destroy()

    with ThreadPoolExecutor(max_workers=len(users)) as executor:
        results = list(executor.map(execute, users))
    assert len({connection for connection, _ in results}) == len(users)
    frappe.db.rollback()  # Start a new MariaDB consistent read after both commits.
    return [result for _, result in results]


def simultaneous_votes():
    case = recovery_case.prepare(partial=False, scheduled=False)
    frappe.db.commit()
    decisions = compete((REVIEWER_1, REVIEWER_2), lambda user: recovery_case.cast(case["new"], user)[0])
    assert sorted(bool(result["transitioned"]) for result in decisions) == [False, True]
    assert frappe.get_all(c.REVISION, filters={"document": case["document"], "docstatus": 1}, pluck="name") == [case["new"]]
    assert frappe.db.get_value(c.REVISION, case["old"], ["docstatus", "superseded_by"]) == (2, case["new"])
    voters = frappe.get_all("Workflow Task", filters={"reference_name": case["new"], "status": "Completed",
                            "action": c.APPROVE_ACTION}, pluck="performed_as")
    assert sorted(voters) == sorted([REVIEWER_1, REVIEWER_2])
    return case["document"]


def simultaneous_attachment(project):
    tag = frappe.generate_hash(length=12)
    file = save_file(f"dms-race-{tag}.txt", tag.encode(), "Project", project, is_private=1)
    frappe.set_user(AUTHOR)
    row = next(row for row in attachments.candidates("Project", {"record": project})["items"] if row["file"] == file.name)
    entry = {key: row[key] for key in ("file", "selection")}
    frappe.db.commit()
    results = compete((AUTHOR, AUTHOR), lambda _: attachments.register_selected(
        "Project", [entry], COMPANY, ARCHIVE_CATEGORY,
    )["items"][0])
    assert sorted(item["status"] for item in results) == ["added", "skipped"], results
    assert len({(item["document"], item["revision"]) for item in results}) == 1
    return results[0]["document"]


def simultaneous_guest(project):
    # Exercise the publication switch in these fixture sessions only.
    frappe.local.conf = frappe._dict(frappe.conf)
    frappe.local.conf[sharing.ENABLED_CONFIG] = 1
    category = frappe.get_doc({"doctype": c.CATEGORY, "category_name": "DMS guest race " + frappe.generate_hash(length=10),
                               "roles_with_access": [{"role": c.READER}],
                               "custom_dinext_full_roles": [{"role": c.READER}],
                               sharing.CATEGORY_POLICY: 1}).insert()
    revision = ingest(filename="guest.txt", content=b"Synthetic last view", title=category.name,
                      company=COMPANY, category=category.name, primary_doctype="Project", primary_name=project,
                      operation_id=frappe.generate_hash())
    submit_revision(revision.name, frappe.generate_hash())
    link = sharing.create_share_link(revision.document, file_version=sharing.ORIGINAL, hide_download_button=0, max_views=1)
    token = parse_qs(urlsplit(link.url).query)["token"][0]
    frappe.db.commit()

    admitted_cookie = []

    def read(_, cookie=None):
        # Independent browsers can share an IP. Keep the admitted visitor's cookie for a return visit.
        frappe.local.request = Request.from_values(
            environ_base={"REMOTE_ADDR": "192.0.2.1"}, headers={"Cookie": cookie} if cookie else None,
        )
        frappe.local.request_ip = frappe.local.request.remote_addr
        frappe.local.cookie_manager = CookieManager()
        frappe.local.conf = frappe._dict(frappe.conf)
        frappe.local.conf[sharing.ENABLED_CONFIG] = 1
        try:
            assert download_shared_document(token, download=1).get_data() == b"Synthetic last view"
            if cookie is None:
                value = frappe.local.cookie_manager.cookies[SHARE_VIEWER_COOKIE]["value"]
                admitted_cookie.append(f"{SHARE_VIEWER_COOKIE}={value}")
            return "opened"
        except frappe.PermissionError:
            return "denied"

    try:
        outcomes = sorted(compete(("Guest", "Guest"), read))
        access_count = frappe.db.get_value(sharing.DOCTYPE, link.name, "access_count")
        assert outcomes == ["denied", "opened"] and access_count == 1, {
            "outcomes": outcomes, "access_count": access_count,
        }
        repeated, = compete(("Guest",), lambda user: read(user, admitted_cookie[0]))
        access_count = frappe.db.get_value(sharing.DOCTYPE, link.name, "access_count")
        assert repeated == "opened" and access_count == 1, {
            "return_visit": repeated, "access_count": access_count,
        }
    finally:
        frappe.set_user("Administrator")
        sharing.revoke_share_link(link.name)
        frappe.db.commit()
    return revision.document


def run():
    frappe.only_for("System Manager")
    assert frappe.conf.allow_tests and frappe.local.site == acceptance_site()
    decisions = simultaneous_votes()
    project = seed_attachment_project("DMS-LOCAL-DEMO Concurrent use " + frappe.generate_hash(length=10))
    try:
        attachment = simultaneous_attachment(project)
        frappe.set_user("Administrator")
        guest = simultaneous_guest(project)
        return {"approved": decisions, "attachment": attachment, "guest": guest}
    finally:
        frappe.set_user("Administrator")
