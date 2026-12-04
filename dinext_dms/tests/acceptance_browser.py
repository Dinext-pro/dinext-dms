"""Issue short-lived fixture sessions for the installed DMS browser contract."""

import json
import sys
from io import BytesIO
from pathlib import Path

import frappe
from document_management.frappe_document_management.page.document_management_console.document_management_console import (
    create_document_from_bytes,
)

from dinext_dms import approvals, constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.tests.fixtures import (
    ARCHIVE_CATEGORY, AUTHOR, COMPANY, CONTROLLED_CATEGORY, READER, REVIEWER_1,
    acceptance_site, acceptance_url, seed, seed_attachment_project, seed_configured_acknowledgment,
    seed_document_metadata_scenarios,
)
from dinext_dms.tests.release_browser import close_tracked_sessions, create_sessions, persist_manifest


def main():
    import pikepdf

    action, target = sys.argv[1:]
    path = Path(target)
    frappe.init(site=acceptance_site(), sites_path=".")
    frappe.connect()
    try:
        frappe.set_user("Administrator")
        assert frappe.conf.allow_tests
        assert frappe.utils.get_site_url(frappe.local.site).rstrip("/") == acceptance_url()
        if action == "close":
            if path.exists():
                close_tracked_sessions(json.loads(path.read_text())["dmsSessions"])
                path.unlink()
            return
        assert action == "seed" and not path.exists()
        frappe.flags.mute_emails = True
        seed()
        run = frappe.generate_hash(length=10)
        project = seed_attachment_project(f"DMS-LOCAL-DEMO Install {run}")
        frappe.share.add("Project", project, REVIEWER_1, read=1, notify=0)
        localization_user = frappe.get_doc({
            "doctype": "User",
            "email": f"dms-localization-{run}@example.test",
            "first_name": "DMS Localization",
            "user_type": "System User",
            "language": "ru",
            "send_welcome_email": 0,
            "roles": [{"role": role} for role in ("System Manager", c.READER)],
        }).insert().name
        native_title = f"DMS standalone {run}"
        with pikepdf.new() as pdf:
            content = BytesIO()
            pdf.add_blank_page()
            pdf.save(content)
            native = create_document_from_bytes(filename=f"{native_title}.pdf", content=content.getvalue(),
                                                title=native_title)
        frappe.set_user(AUTHOR)
        rows = {}
        for category in (ARCHIVE_CATEGORY, CONTROLLED_CATEGORY):
            revision = ingest(filename="install.txt", content=b"Synthetic install", title=f"{category} {run}",
                              operation_id=frappe.generate_hash(), company=COMPANY, category=category,
                              primary_doctype="Project", primary_name=project)
            rows[category] = {"document": revision.document, "revision": revision.name, "title": revision.title}
        approvals.request_review(rows[CONTROLLED_CATEGORY]["revision"], frappe.generate_hash())
        frappe.set_user("Administrator")
        frappe.db.commit()
        acknowledgment = seed_configured_acknowledgment()
        metadata = seed_document_metadata_scenarios()
        frappe.set_user("Administrator")
        frappe.share.add("Project", metadata["show"]["project"], localization_user, read=1, notify=0)
        frappe.db.commit()
        create_sessions({}, path, users=["Administrator", AUTHOR, READER, REVIEWER_1, localization_user])
        data = json.loads(path.read_text())
        data.pop("dmsScheduledRelease")
        data["dmsLocalizationUser"] = localization_user
        data.update(dmsMetadataLayout=metadata, dmsConfiguredAcknowledgment=acknowledgment, dmsSidebarWorkflowHelp={**rows[CONTROLLED_CATEGORY], "user": REVIEWER_1, "state": c.PENDING},
                    dmsSidebarLifecycle={"direct": rows[ARCHIVE_CATEGORY]},
                    dmsProviders={"native": {"document": native["docname"], "title": native_title},
                                  "managed": rows[CONTROLLED_CATEGORY]})
        persist_manifest(path, data)
    finally:
        frappe.destroy()


if __name__ == "__main__":
    main()
