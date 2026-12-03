"""Committed, multi-connection acceptance test on the localhost synthetic DMS project.

Run from the bench root:
    bench --site localhost execute dinext_dms.tests.test_release_concurrency.run

The manual runner commits its fixtures so MariaDB contenders and the normal RQ worker
can see them. It leaves the three documents together under the returned project.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep
from unittest.mock import patch

import frappe
from frappe.utils import getdate, now_datetime

from dinext_dms import api, constants as c, release, revisions
from dinext_dms.ingestion import ingest
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, seed_attachment_project


def _expect(condition, message):
    if not condition:
        raise AssertionError(message)


def _waiting_successor(project, scenario):
    frappe.set_user(AUTHOR)
    title = f"DMS release concurrency {scenario}"
    first = ingest(
        title=title, filename="first.txt", content=b"First synthetic edition", operation_id=frappe.generate_hash(),
        company=COMPANY, category=ARCHIVE_CATEGORY, primary_doctype="Project", primary_name=project,
    )
    revisions.submit_revision(first.name, frappe.generate_hash())
    today = getdate()
    second = ingest(
        title=title, filename="second.txt", content=b"Second synthetic edition", operation_id=frappe.generate_hash(),
        document=first.document, field_values={c.EFFECTIVE_DATE: str(today)},
    )
    yesterday = today - timedelta(days=1)
    with (
        patch.object(release, "getdate", side_effect=lambda value=None: getdate(value) if value else yesterday),
        patch.object(release, "now_datetime", return_value=now_datetime() - timedelta(days=1)),
    ):
        accepted = revisions.submit_revision(second.name, frappe.generate_hash())
    _expect(accepted.publication_status == c.AWAITING_EFFECTIVE_DATE and accepted.docstatus == 0,
            "The direct confirmation did not create a waiting revision")
    frappe.db.commit()
    return first.document, first.name, second.name


def _action(name, action):
    if action == "activate":
        return release.activate_revision(name)
    try:
        api.discard_draft(name)
    except frappe.ValidationError:
        return "discard denied"
    return "withdrawn"


def _contender(site, sites_path, user, name, action, connection_id):
    frappe.init(site=site, sites_path=sites_path)
    frappe.connect()
    try:
        frappe.set_user(user)
        connection_id.put(frappe.db.sql("select connection_id()")[0][0])
        outcome = _action(name, action)
        frappe.db.commit()
        return outcome
    except Exception:
        frappe.db.rollback()
        raise
    finally:
        frappe.destroy()


def _observe_lock_wait(connection_id, contender):
    # PROCESSLIST shows the site's own MariaDB sessions without global PROCESS privileges.
    deadline = monotonic() + 20
    while monotonic() < deadline:
        if contender.done():
            raise AssertionError(f"The second operation ended before the first committed: {contender.result()}")
        for row in frappe.db.sql("show full processlist", as_dict=True):
            statement = (row.get("Info") or "").lower()
            if row.get("Id") == connection_id and "tabdocument" in statement and "for update" in statement:
                return
        sleep(0.05)
    raise AssertionError(f"MariaDB did not show connection {connection_id} waiting for the Document lock")


def _race(project, first_action):
    loser = "discard" if first_action == "activate" else "activate"
    document, old, new = _waiting_successor(project, first_action + " first")
    revisions.lock_revision(new)
    first_id = frappe.db.sql("select connection_id()")[0][0]
    connection_id = Queue()
    with ThreadPoolExecutor(max_workers=1) as pool:
        contender = pool.submit(
            _contender, frappe.local.site, frappe.local.sites_path, AUTHOR, new, loser, connection_id,
        )
        try:
            second_id = connection_id.get(timeout=20)
            _expect(first_id != second_id, "The operations must use different MariaDB connections")
            _observe_lock_wait(second_id, contender)
            winner_result = _action(new, first_action)
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            raise
        loser_result = contender.result(timeout=30)

    card = frappe.get_doc(c.DOCUMENT, document)
    previous = frappe.get_doc(c.REVISION, old)
    successor = frappe.get_doc(c.REVISION, new)
    _expect(not card.get(c.WORKING), "A completed race left a working revision")
    if first_action == "discard":
        _expect((winner_result, loser_result) == ("withdrawn", False), "Activation won after discard")
        _expect(card.get(c.EFFECTIVE) == old and previous.docstatus == 1 and successor.docstatus == 0
                and successor.publication_status == c.WITHDRAWN, "Discard changed the effective edition")
    else:
        _expect((winner_result, loser_result) == (True, "discard denied"), "Discard won after activation")
        _expect(card.get(c.EFFECTIVE) == new and successor.docstatus == 1 and previous.docstatus == 2
                and previous.superseded_by == new, "Native replacement did not finish")
    _only_submitted(document)
    return {"document": document, "first": first_action, "connections": [first_id, second_id],
            "wait_observed": True, "results": [winner_result, loser_result]}


def _run_worker(revision=None):
    method = "dinext_dms.release.activate_due_revisions"
    scheduled = frappe.get_hooks("scheduler_events").get("cron", {}).get("*/5 * * * *", [])
    _expect(method in scheduled, "The production method is not registered on the five-minute cron")
    if revision:
        method = release.activate_revision
    job = frappe.enqueue(method, queue="short", job_id="dms-release-test-" + frappe.generate_hash(),
                         is_async=True, **({"name": revision} if revision else {}))
    deadline = monotonic() + 240
    while monotonic() < deadline:
        job.refresh()
        status = job.get_status(refresh=False)
        if status == "finished":
            _expect(job.started_at and job.ended_at and job.worker_name, "RQ did not record worker execution")
            return {"job": job.id, "worker": job.worker_name, "started": str(job.started_at), "ended": str(job.ended_at)}
        if status in {"failed", "stopped", "canceled"}:
            raise AssertionError(f"RQ job {job.id} ended with {status}: {job.exc_info}")
        sleep(1)
    raise TimeoutError(f"RQ job {job.id} did not finish within four minutes")


def _only_submitted(document):
    submitted = frappe.get_all(c.REVISION, filters={"document": document, "docstatus": 1}, pluck="name")
    pointer = frappe.db.get_value(c.DOCUMENT, document, c.EFFECTIVE)
    _expect(submitted == [pointer], f"{document}: submitted revisions do not match the effective pointer")
    return pointer


def _publication(document, old, new):
    # A worker commits over a separate connection. Start a fresh consistent read.
    frappe.db.rollback()
    return (
        frappe.db.get_value(c.DOCUMENT, document, [c.EFFECTIVE, c.WORKING]),
        frappe.db.get_value(c.REVISION, old, ["docstatus", "superseded_by", "modified"]),
        frappe.db.get_value(c.REVISION, new, ["docstatus", "publication_status", "modified"]),
    )


def _worker_and_replay(project):
    document, old, new = _waiting_successor(project, "RQ worker")
    frappe.set_user("Administrator")
    due = frappe.get_all(
        c.REVISION, filters={"docstatus": 0, "publication_status": c.AWAITING_EFFECTIVE_DATE},
        or_filters=[["effective_date", "<=", getdate()], ["effective_date", "is", "not set"]], pluck="name",
    )
    _expect(new in due, "The synthetic revision must be due for release")
    # A shared Desk site can contain other due editions. Exercise only our own in that case.
    only_revision = new if set(due) != {new} else None
    first = _run_worker(only_revision)
    published = _publication(document, old, new)
    _expect(published[0] == (new, None) and published[1][:2] == (2, new)
            and published[2][:2] == (1, c.EFFECTIVE_STATUS), "The RQ worker did not submit and supersede")
    repeat = _run_worker(only_revision)
    _expect(_publication(document, old, new) == published, "Repeating the cron changed the editions")
    _only_submitted(document)
    return {"document": document, "predecessor": old, "successor": new, "jobs": [first, repeat]}


def run():
    from dinext_dms.tests.fixtures import acceptance_site

    if frappe.local.site != acceptance_site() or not frappe.conf.allow_tests:
        raise RuntimeError("Run this committed test on the localhost DMS acceptance site")
    frappe.only_for("System Manager")
    project = seed_attachment_project("DMS release concurrency " + frappe.generate_hash(length=12))
    try:
        return {"project": project, "races": [_race(project, "discard"), _race(project, "activate")],
                "worker": _worker_and_replay(project)}
    finally:
        frappe.set_user("Administrator")
