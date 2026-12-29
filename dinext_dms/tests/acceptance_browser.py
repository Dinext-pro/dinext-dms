"""Issue short-lived fixture sessions for the installed DMS browser contract."""

import json
import re
import sys
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.model.delete_doc import check_if_doc_is_dynamically_linked, check_if_doc_is_linked
from document_management.frappe_document_management.page.document_management_console.document_management_console import (
    create_document_from_bytes,
)

from dinext_dms import constants as c
from dinext_dms.catalog import unlink
from dinext_dms.console import update_tags
from dinext_dms.ingestion import ingest
from dinext_dms.processing import process_version
from dinext_dms.revisions import submit_revision
from dinext_dms.versions import version_filters
from dinext_dms.tests.fixtures import start_review
from dinext_dms.tests.fixtures import (
    ARCHIVE_CATEGORY, AUTHOR, COMPANY, CONTROLLED_CATEGORY, READER, REVIEWER_1,
    acceptance_site, acceptance_url, seed, seed_attachment_project, seed_configured_acknowledgment, seed_custom_form_target,
    seed_document_metadata_scenarios, seed_primary_context_access, seed_revision_author_scenario, seed_revision_exit_scenarios,
    seed_workflow_diagram_scenario, seed_workflow_request_cards,
)
from dinext_dms.tests.release_browser import close_tracked_sessions, create_sessions, persist_manifest
from dinext_dms.tests.test_thumbnails import sample_pdf


def seed_layout_fixtures(project, tag_project):
    token = frappe.generate_hash(length=10)
    # The console also searches the open PDF, so use plain words for the layout fixtures.
    pdf_title = f"DMS Grid PDF {token}"
    text_title = f"DMS Grid Text {token}"
    source = {
        "company": COMPANY,
        "category": ARCHIVE_CATEGORY,
        "primary_doctype": "Project",
        "primary_name": project,
    }
    effective = ingest(
        filename="grid.pdf", content=sample_pdf(), title=pdf_title,
        operation_id=frappe.generate_hash(), **source,
    )
    submit_revision(effective.name, frappe.generate_hash())
    working = ingest(
        filename="grid-draft.pdf", content=sample_pdf((0, 175, 0)), title=pdf_title,
        operation_id=frappe.generate_hash(), document=effective.document,
    )
    text = ingest(
        filename="grid-note.txt", content=b"Test text with no PDF preview", title=text_title,
        operation_id=frappe.generate_hash(), **source,
    )
    submit_revision(text.name, frappe.generate_hash())
    tags = []
    for label, color in (("A", "#744d70"), ("B", "#5e64ff"), ("C", "#e2e8f0")):
        tag = frappe.get_doc({
            "doctype": "Document Tag", "tag_name": f"Contrast {label} {token}", "color": color,
        }).insert(ignore_permissions=True)
        tags.append(tag.name)
    update_tags(text.document, add=tags)
    from dinext_dms import rag_config, tagging

    marker = f"Revision tag sample {token}"
    auto_tag = frappe.get_doc({
        "doctype": "Document Tag", "tag_name": f"Draft match {token}",
        "matching_algorithm": "Exact match", "match_pattern": marker,
    }).insert(ignore_permissions=True).name
    with patch("dinext_dms.ingestion.enqueue_processing"):
        tag_base = ingest(filename="tagging-original.txt", content=f"Initial content {token}".encode(), title=marker,
                          operation_id=frappe.generate_hash(), **{**source, "primary_name": tag_project})
        submit_revision(tag_base.name, frappe.generate_hash())
        tagged = ingest(filename="tagging-draft.txt", content=marker.encode(), title=marker,
                        operation_id=frappe.generate_hash(), document=tag_base.document)
    # Keep the fixture transaction intact while supplying OCR for the classification rule.
    frappe.db.set_value(
        c.VERSION, version_filters(tagged.document, name=tagged.source_version_id),
        {"ocr_status": "Completed", "ocr_content": marker},
    )
    with patch.object(rag_config, "chat_configured", return_value=False):
        tagging.tag_revision(tagged.name)
    return {
        "dmsGridThumbnails": {"pdf": pdf_title, "text": text_title, "effective": effective.name, "tags": tags},
        "dmsSearchToolbar": {"document": effective.document, "title": pdf_title},
        "dmsSidebarHeader": {"effective": effective.name, "working": working.name},
        "dmsDraftTagging": {"document": tagged.document, "revision": tagged.name, "effective": tag_base.name, "tag": auto_tag},
    }


def seed_original_preview_fixtures():
    from PIL import Image

    seed(with_workflow=False)
    token = frappe.generate_hash(length=10)
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Original Preview {token}")
    frappe.share.add("Project", project, READER, read=1, notify=0)
    empty = frappe.get_doc({"doctype": c.DOCUMENT, "title": f"DMS Empty Original Preview {token}"}).insert().name
    previous = frappe.session.user
    content = f"File content <strong>{token}</strong>"
    with BytesIO() as png, BytesIO() as tiff:
        image = Image.new("RGB", (24, 16), (41, 101, 167))
        image.save(png, format="PNG")
        image.save(tiff, format="TIFF")
        image_bytes, tiff_bytes = png.getvalue(), tiff.getvalue()

    def draft(filename, data, document=None):
        return ingest(
            title=f"DMS Original Preview {token} {filename}", filename=filename, content=data,
            document=document, operation_id=frappe.generate_hash(length=24),
            company=None if document else COMPANY, category=None if document else ARCHIVE_CATEGORY,
            primary_doctype=None if document else "Project", primary_name=None if document else project,
        )

    try:
        frappe.set_user(AUTHOR)
        with patch.object(frappe, "enqueue"):
            original = draft("original.txt", content.encode())
            submit_revision(original.name, frappe.generate_hash(length=24))
            working = draft("working.png", image_bytes, original.document)
            pdf = draft("ready.pdf", sample_pdf())
            submit_revision(pdf.name, frappe.generate_hash(length=24))
            unsupported = draft("unsupported.tiff", tiff_bytes)
            submit_revision(unsupported.name, frappe.generate_hash(length=24))
    finally:
        frappe.set_user(previous)
    return {
        "editor": AUTHOR, "reader": READER, "document": original.document,
        "effective": original.name, "working": working.name, "text": content,
        "pdf": {"document": pdf.document, "revision": pdf.name},
        "unsupported": {"document": unsupported.document, "revision": unsupported.name},
        "empty": empty,
    }


def seed_preview_viewer_fixtures():
    from dinext_dms.tests.preview_samples import drawing_dxf, model_glb

    seed(with_workflow=False)
    token = frappe.generate_hash(length=10)
    legacy_actions = "frappe.workflow.doctype.workflow_action.workflow_action.create_workflow_actions_for_roles"
    with patch(legacy_actions):
        project = seed_attachment_project(f"DMS-LOCAL-DEMO DXF and GLB {token}", unique_name=True)
    scope = {
        "company": COMPANY, "category": ARCHIVE_CATEGORY, "primary_doctype": "Project", "primary_name": project,
    }
    previous = frappe.session.user

    def archive(title, filename, content):
        revision = ingest(title=f"DMS {token} {title}", filename=filename, content=content,
                          operation_id=frappe.generate_hash(length=24), **scope)
        submit_revision(revision.name, frappe.generate_hash(length=24))
        return revision

    def reference(revision):
        return {"document": revision.document, "revision": revision.name}

    try:
        frappe.set_user(AUTHOR)
        with patch.object(frappe, "enqueue"):
            sheets = archive("Mounting plate — drawing", "mounting-plate.dxf", drawing_dxf(binary=True))
            model_space = archive("Mounting plate — model space", "model-space.dxf", drawing_dxf(sheets=False))
            failed = archive("Invalid drawing", "failed.dxf", b"0\nSECTION\n2\nHEADER\n")
            model = archive("Support bracket — model", "support-bracket.glb", model_glb())
            working = ingest(title=model.title, filename="support-bracket-working.glb", content=model_glb(working=True),
                             operation_id=frappe.generate_hash(length=24), document=model.document)
        frappe.db.commit()
        for revision in (sheets, model_space, failed):
            process_version(revision.document, revision.source_version_id)
    finally:
        frappe.set_user(previous)
    return {
        "editor": AUTHOR, "project": project, "query": token, "sheets": reference(sheets),
        "modelSpace": reference(model_space), "failedDrawing": reference(failed),
        "model": {**reference(model), "working": working.name},
    }


def close_custom_form_target(fixture):
    doctype = fixture["doctype"]
    if fixture["name"] != doctype or not re.fullmatch(r"DMS Acceptance Link [A-Z0-9]{8}", doctype):
        raise ValueError("Expected a synthetic DMS acceptance DocType")

    meta = frappe.db.get_value("DocType", doctype, ["custom", "issingle", "module"], as_dict=True)
    if not meta:
        return
    if not (meta.custom and meta.issingle and meta.module == "Dinext DMS"):
        raise ValueError(f"Unexpected metadata for test DocType {doctype}")

    references = frappe.get_all(
        c.REFERENCE,
        filters={"target_doctype": doctype, "target_name": doctype},
        fields=["name", "document", "relation"],
    )
    if any(row.document != fixture["document"] or row.relation != "Related" for row in references):
        raise ValueError(f"Unexpected references for test DocType {doctype}")

    for row in references:
        unlink(row.document, row.name)
    meta = frappe.get_doc("DocType", doctype)
    check_if_doc_is_linked(meta)
    check_if_doc_is_dynamically_linked(meta)
    frappe.delete_doc(doctype, doctype)
    frappe.delete_doc("DocType", doctype)
    frappe.db.commit()


def seed_checklist_revision(project):
    from dinext_common.checklists import api, schema
    from dinext_dms.access import permission_user
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    create_custom_fields({schema.ITEM_TYPE: [
        {"fieldname": "custom_dms_qa_checklist_project", "label": "QA Project",
         "fieldtype": "Link", "options": "Project", "insert_after": "completed", "allow_on_submit": 1},
        {"fieldname": "custom_dms_qa_checklist_count", "label": "QA Item Count", "fieldtype": "Int",
         "default": "7", "insert_after": "custom_dms_qa_checklist_project", "allow_on_submit": 1},
        {"fieldname": "custom_dms_qa_checklist_policy", "label": "QA Policy", "fieldtype": "Data",
         "default": "Revision approval", "insert_after": "custom_dms_qa_checklist_count", "read_only": 1,
         "read_only_depends_on": "eval:0"},
    ]})
    settings = frappe.get_single(schema.SETTINGS)
    if c.REVISION not in schema.enabled_types():
        settings.append("enabled_doctypes", {"reference_doctype": c.REVISION})
        settings.save()
    token = frappe.generate_hash(length=12)
    with permission_user(AUTHOR):
        revision = ingest(
            filename="checklist-browser.txt", content=b"Synthetic checklist acceptance", title=f"Checklist QA {token}",
            operation_id=token, company=COMPANY, category=ARCHIVE_CATEGORY, primary_doctype="Project", primary_name=project,
        )
        checklist = api.prepare_list(c.REVISION, revision.name, "Revision QA")["list"]
        key = checklist["checklist_key"]
        api.save(c.REVISION, revision.name, str(revision.modified), {
            "lists": [checklist],
            "items": [
                {"checklist_key": key, "subject": "Collect files", "completed": 1},
                {"checklist_key": key, "subject": "Sign acceptance", "completed": 0},
            ],
        })
    return {"document": revision.document, "revision": revision.name, "project": project, "doctype": c.REVISION,
            "actor": AUTHOR}


def main():
    import pikepdf

    action, target = sys.argv[1:]
    path = Path(target)
    custom_form_path = path.with_suffix(".custom-form.json")
    frappe.init(site=acceptance_site(), sites_path=".")
    frappe.connect()
    try:
        frappe.set_user("Administrator")
        assert frappe.conf.allow_tests
        assert frappe.utils.get_site_url(frappe.local.site).rstrip("/") == acceptance_url()
        if action == "close":
            data = json.loads(path.read_text()) if path.exists() else {}
            try:
                if primary := data.get("dmsPrimaryContextAccess"):
                    frappe.db.set_single_value(c.SETTINGS, c.ALLOW_WITHOUT_PRIMARY_READ, primary["initial"])
                    frappe.clear_document_cache(c.SETTINGS, c.SETTINGS)
                if custom_form_path.exists():
                    close_custom_form_target(json.loads(custom_form_path.read_text()))
                    custom_form_path.unlink()
            except Exception:
                frappe.db.rollback()
                raise
            finally:
                close_tracked_sessions(data.get("dmsSessions", {}))
            path.unlink(missing_ok=True)
            return
        assert action in {"seed", "seed-checklists", "primary", "required-tasks", "original-preview", "preview-viewers"} and not (
            path.exists() or custom_form_path.exists()
        )
        frappe.flags.mute_emails = True
        if action == "primary":
            primary = seed_primary_context_access()
            frappe.db.commit()
            create_sessions(primary, path, key="dmsPrimaryContextAccess", users=["Administrator", AUTHOR, READER])
            return
        if action == "required-tasks":
            exits = seed_revision_exit_scenarios()
            frappe.db.commit()
            create_sessions(exits, path, key="dmsRevisionExit", users=[AUTHOR, REVIEWER_1])
            return
        if action == "original-preview":
            originals = seed_original_preview_fixtures()
            frappe.db.commit()
            create_sessions(originals, path, key="dmsOriginalPreviews", users=["Administrator", AUTHOR, READER])
            return
        if action == "preview-viewers":
            viewers = seed_preview_viewer_fixtures()
            create_sessions(viewers, path, key="dmsPilotViewers", users=[AUTHOR])
            return
        seed()
        if frappe.local.site == "ci.test" and not frappe.is_setup_complete():
            from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

            setup_complete({"enable_telemetry": 0})
            if not frappe.is_setup_complete():
                raise RuntimeError("Desk setup did not complete on the CI site.")
        run = frappe.generate_hash(length=10)
        project = seed_attachment_project(f"DMS-LOCAL-DEMO Install {run}")
        tag_project = seed_attachment_project(f"DMS-LOCAL-DEMO Revision Tags {run}")
        frappe.share.add("Project", project, REVIEWER_1, read=1, notify=0)
        frappe.share.add("Project", tag_project, READER, read=1, notify=0)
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
        start_review(rows[CONTROLLED_CATEGORY]["revision"], frappe.generate_hash())
        layout = seed_layout_fixtures(project, tag_project)
        frappe.set_user("Administrator")
        checklist_revision = seed_checklist_revision(project) if action == "seed-checklists" else None
        frappe.db.commit()
        acknowledgment = seed_configured_acknowledgment(publish_successor=True)
        doctype = "DMS Acceptance Link " + frappe.generate_hash(length=8).upper()
        document = layout["dmsSearchToolbar"]["document"]
        custom_form = {"doctype": doctype, "name": doctype, "document": document}
        persist_manifest(custom_form_path, custom_form)
        seed_custom_form_target(document, doctype)
        metadata = seed_document_metadata_scenarios()
        diagram = seed_workflow_diagram_scenario()
        requests = seed_workflow_request_cards()
        exits = seed_revision_exit_scenarios()
        originals = seed_original_preview_fixtures()
        frappe.set_user("Administrator")
        viewers = seed_preview_viewer_fixtures()
        primary = seed_primary_context_access()
        frappe.set_user("Administrator")
        revision_author = seed_revision_author_scenario()
        if frappe.local.site == "ci.test":
            from dinext_common.portal import search_settings
            from dinext_dms.portal_search import PROVIDER

            settings = frappe.get_single(search_settings.SETTINGS)
            settings.enabled = 1
            provider = next((row for row in settings.providers if row.provider_id == PROVIDER), None)
            if provider is None:
                provider = settings.append("providers", {"provider_id": PROVIDER})
            provider.enabled = 1
            language = next((row for row in settings.language_profiles if row.language == "ru"), None)
            if language is None:
                language = settings.append("language_profiles", {"language": "ru"})
            language.enabled = 1
            settings.save()
        frappe.share.add("Project", metadata["show"]["project"], localization_user, read=1, notify=0)
        frappe.db.commit()
        create_sessions({}, path, users=["Administrator", AUTHOR, READER, REVIEWER_1, localization_user,
                                         revision_author["author"]])
        data = json.loads(path.read_text())
        data.pop("dmsScheduledRelease")
        data["dmsCustomTarget"] = custom_form
        data["dmsLocalizationUser"] = localization_user
        data["dmsWorkflowDiagram"] = diagram
        data["dmsWorkflowRequests"] = requests
        data["dmsRevisionExit"] = exits
        data["dmsOriginalPreviews"] = originals
        data["dmsPilotViewers"] = viewers
        data["dmsPrimaryContextAccess"] = primary
        data["dmsRevisionAuthor"] = revision_author
        if checklist_revision:
            data["dmsChecklists"] = checklist_revision
        data.update(layout)
        data.update(dmsMetadataLayout=metadata, dmsConfiguredAcknowledgment=acknowledgment, dmsSidebarWorkflowHelp={**rows[CONTROLLED_CATEGORY], "user": REVIEWER_1, "state": c.PENDING},
                    dmsSidebarLifecycle={"direct": rows[ARCHIVE_CATEGORY]},
                    dmsProviders={"native": {"document": native["docname"], "title": native_title},
                                  "managed": rows[CONTROLLED_CATEGORY]})
        persist_manifest(path, data)
    except Exception:
        frappe.db.rollback()
        # A failed metadata fixture can roll back its Server Script after Frappe cached the event map.
        frappe.cache.delete_value("server_script_map")
        raise
    finally:
        frappe.destroy()


if __name__ == "__main__":
    main()
