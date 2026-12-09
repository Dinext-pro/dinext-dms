"""A small, committed only by its caller, backup/restore acceptance fixture."""

import frappe
from frappe.utils import add_days, getdate
from dinext_common.workflow_approval import request_receipts
from dinext_common.workflow_approval.api import vote

from dinext_dms import approvals, catalog, constants as c, release
from dinext_dms.ingestion import ingest
from dinext_dms.storage import write_blob
from dinext_dms.tests.fixtures import start_review, workflow_vote_actor
from dinext_dms.tests.fixtures import AUTHOR, COMPANY, CONTROLLED_CATEGORY, READER, REVIEWER_1, REVIEWER_2, seed, seed_attachment_project
from dinext_dms.versions import version_filters

COMMENT = "Synthetic recovery decision"


def cast(name, user, *, represented=False):
    frappe.set_user(user)
    if represented:
        frappe.session.data.impersonated_by = "Administrator"
    task = frappe.db.get_value("Workflow Task", {
        "reference_doctype": c.REVISION, "reference_name": name, "approver": user, "status": "Working",
    })
    assert task, f"Missing open task on {name} for {user}"
    request_id = frappe.generate_hash()
    receipt = request_receipts.request_key("Vote", request_id)
    result = vote(task, action=c.APPROVE_ACTION, comment=COMMENT, request_id=request_id)
    return result, receipt


def prepare(*, partial=True, scheduled=True):
    from io import BytesIO
    import pikepdf

    frappe.only_for("System Manager")
    seed()
    run = frappe.generate_hash(length=10)
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Recovery {run}")
    for user in (REVIEWER_1, REVIEWER_2, READER):
        frappe.share.add("Project", project, user, read=1, notify=0)
    frappe.set_user(AUTHOR)
    old = ingest(title=f"DMS Recovery {run}", filename="initial.txt", content=b"Approved recovery copy",
                 operation_id=frappe.generate_hash(), company=COMPANY, category=CONTROLLED_CATEGORY,
                 primary_doctype="Project", primary_name=project)
    with pikepdf.new() as pdf:
        pdf.add_blank_page()
        stream = BytesIO()
        pdf.save(stream)
        preview = write_blob(old.source_version_id, "preview", stream.getvalue())
    frappe.db.set_value(c.VERSION, version_filters(old.document, name=old.source_version_id), "preview_checksum", preview)
    start_review(old.name, frappe.generate_hash())
    for user in (REVIEWER_1, REVIEWER_2):
        cast(old.name, user)
    frappe.set_user("Administrator")
    catalog.link(old.document, "Company", COMPANY, revision=old.name, relation="Evidence")
    frappe.set_user(AUTHOR)
    new = ingest(document=old.document, title=old.title, filename="amendment.txt", content=b"Future recovery copy",
                 operation_id=frappe.generate_hash(), field_values={c.EFFECTIVE_DATE: str(add_days(getdate(), 7))} if scheduled else {})
    start_review(new.name, frappe.generate_hash())
    receipt = performer = None
    try:
        if partial:
            frappe.set_user("Administrator")
            with workflow_vote_actor(REVIEWER_1, "Administrator") as performer:
                _, receipt = cast(new.name, REVIEWER_1, represented=performer != REVIEWER_1)
            assert frappe.db.exists("Workflow Request Receipt", receipt)
    finally:
        frappe.set_user("Administrator")
    return {
        "document": old.document, "old": old.name, "new": new.name,
        "partial_receipt": receipt, "partial_performer": performer,
    }


def resume(case):
    from unittest.mock import patch

    old, new = case["old"], case["new"]
    cast(new, REVIEWER_2)
    frappe.set_user("Administrator")
    current = frappe.get_doc(c.REVISION, new)
    assert current.publication_status == c.AWAITING_EFFECTIVE_DATE
    assert frappe.db.get_value(c.DOCUMENT, case["document"], c.EFFECTIVE) == old
    with patch("dinext_dms.release.getdate", side_effect=lambda value=None: getdate(value or current.effective_date)):
        assert release.activate_revision(new)
        assert not release.activate_revision(new)
    assert frappe.db.get_value(c.REVISION, old, ["docstatus", "superseded_by"]) == (2, new)
    assert frappe.db.get_value(c.DOCUMENT, case["document"], c.EFFECTIVE) == new
    assert frappe.get_all(c.REVISION, filters={"document": case["document"], "docstatus": 1}, pluck="name") == [new]
    return {"continued": True, "effective": new, "superseded": old}
