"""Seed revision-authorized PDFs and File folders for the live folder browser scenarios."""

import json
import sys
from pathlib import Path

import frappe

from dinext_dms.ingestion import ingest
from dinext_dms.revisions import submit_revision
from dinext_dms.tests.fixtures import (
    ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, acceptance_site, acceptance_url, seed, seed_attachment_project,
)
from dinext_dms.tests.release_browser import close_tracked_sessions, create_sessions
from dinext_dms.tests.test_thumbnails import sample_pdf


def seed_folders():
    from dinext_dms.folders import manage_folder

    frappe.set_user("Administrator")
    seed(with_workflow=False)
    token = frappe.generate_hash(length=10)
    project = seed_attachment_project(f"DMS-LOCAL-DEMO Folders {token}", unique_name=True)
    frappe.share.add("Project", project, READER, read=1, notify=0)
    frappe.set_user(AUTHOR)
    title = f"DMS-LOCAL-DEMO Folders {token}"

    def folder(label, parent=""):
        return manage_folder("create", parent=parent, title=label)["name"]

    root = folder(title)
    child_title = f"Nested {token}"
    child = folder(child_title, root)
    paging = folder("Pages " + token, root)
    for index in range(28):
        folder(f"Page {index:02d}", paging)

    def publish(label, location):
        revision = ingest(
            filename="folder-preview.pdf", content=sample_pdf(), operation_id=frappe.generate_hash(),
            title=label, company=COMPANY, category=ARCHIVE_CATEGORY,
            primary_doctype="Project", primary_name=project,
            field_values={"folder": location} if location else {},
        )
        submit_revision(revision.name, frappe.generate_hash())
        return revision

    first = publish("Folder example " + token, root)
    for index in range(1, 4):
        publish(f"Folder example {index} {token}", root)
    inside = publish("Child example " + token, child)
    outside = publish("Outside example " + token, "")
    scope_fixture = seed_access_scenarios(project, token, root)
    return {
        "parent": root, "parent_label": title, "child": child, "child_label": child_title,
        "pages": paging, "pages_label": "Pages " + token, "document": first.document,
        "revision": first.name, "document_title": first.title, "outside_title": outside.title,
        "child_document": inside.document, "child_title": inside.title, "editor": AUTHOR,
        "reader": READER, "reader_label": frappe.get_cached_value("User", READER, "full_name"),
        "category": ARCHIVE_CATEGORY, "company": COMPANY, "project": project,
        "scoped": scope_fixture,
    }


def seed_access_scenarios(project, token, root):
    from frappe.utils.file_manager import save_file

    from dinext_dms import attachments, constants as c, folders, scope_access as scope

    frappe.set_user("Administrator")
    view_role = frappe.get_doc(doctype="Role", role_name=f"DMS Browser Observer {token}", desk_access=1).insert().name
    department = frappe.get_doc(
        doctype="Department",
        department_name=f"Regional records and compliance department for long-term document archival {token}",
        company=COMPANY,
    ).insert().name
    manager = frappe.get_doc(
        doctype="User", email=f"dms-browser-manager-{token}@example.test",
        first_name="DMS Browser Manager", user_type="System User", language="ru", send_welcome_email=0,
        roles=[{"role": role} for role in ("System Manager", c.EDITOR, c.READER)],
    ).insert().name
    editable_category = frappe.get_doc({
        "doctype": c.CATEGORY, "category_name": f"DMS Browser Permissions {token}",
        scope.ROLE_ROWS: [{"role": role} for role in (view_role, c.READER, c.EDITOR)],
        scope.FULL_ROLES: [{"role": c.EDITOR}],
    }).insert().name
    category = frappe.get_doc({
        "doctype": c.CATEGORY, "category_name": f"DMS Test Private {token}",
        scope.ROLE_ROWS: [{"role": c.EDITOR}], scope.FULL_ROLES: [{"role": c.EDITOR}],
    }).insert()
    frappe.set_user(AUTHOR)
    title = f"Test Access {token}"
    parent_label = f"Folder permissions {token}"
    parent = folders.manage_folder("create", parent=root, title=parent_label, access={
        "inherit": False, "version": "",
        "assignments": {"full_roles": [c.EDITOR], "read_roles": [], "full_departments": [], "read_departments": []},
    })["name"]
    editable = folders.manage_folder("create", parent=parent, title=title)["name"]
    second_label = f"Folder settings from two tabs {token}"
    second = folders.manage_folder("create", parent=parent, title=second_label)["name"]
    frappe.set_user(manager)
    localized_label = f"Папка для проверки полномочий {token}"
    folders.manage_folder("create", parent=parent, title=localized_label)
    frappe.set_user(AUTHOR)
    config = scope.settings_row(editable)
    ordinary = save_file(f"Ordinary-{token}.txt", f"ordinary test {token}".encode(),
                         "Project", project, is_private=1)
    original = save_file(f"Protected-{token}.txt", f"source test {token}".encode(),
                         "Project", project, is_private=0)
    old_url = original.file_url
    candidate = next(row for row in attachments.candidates("Project", {"record": project})["items"]
                     if row["file"] == original.name)
    registered = attachments._register_one("Project", candidate, COMPANY, category.name)
    original.reload()
    return {"folder": editable, "label": title, "settings": config.name, "category": category.name,
            "parent_label": parent_label, "parent": parent, "second_label": second_label, "second": second,
            "localized_label": localized_label,
            "manager": manager, "view_role": view_role, "department": department, "token": token,
            "editable_category": editable_category,
            "public_url": old_url, "protected_url": original.file_url, "protected_name": original.file_name,
            "protected_content": f"source test {token}",
            "protected_file": original.name, "ordinary_file": ordinary.name, "ordinary_name": ordinary.file_name,
            "revision": registered["revision"], "document": registered["document"]}


def main():
    action, filename = sys.argv[1:]
    path = Path(filename)
    frappe.init(site=acceptance_site(), sites_path=".")
    frappe.connect()
    try:
        frappe.set_user("Administrator")
        assert frappe.conf.allow_tests and frappe.utils.get_site_url(frappe.local.site).rstrip("/") == acceptance_url()
        if action == "close":
            if path.exists():
                close_tracked_sessions(json.loads(path.read_text())["dmsSessions"])
                path.unlink()
            return
        if action != "seed" or path.exists():
            raise ValueError("Expected seed and a new private manifest")
        frappe.flags.mute_emails = True
        data = seed_folders()
        frappe.db.commit()
        frappe.set_user("Administrator")
        create_sessions(data, path, key="dmsFolders", users=["Administrator", AUTHOR, READER, data["scoped"]["manager"]])
    finally:
        frappe.destroy()


if __name__ == "__main__":
    main()
