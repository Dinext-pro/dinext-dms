"""Exercise the native uploader on the old package and read the exact same version after migrate."""

import hashlib
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import frappe
import pikepdf
import document_management
from document_management.frappe_document_management.page.document_management_console import document_management_console as console
from document_management.frappe_document_management.utils.file_crypto import read_file_bytes
from document_management.frappe_document_management.utils.folder_ingestion import ingest_file


def seed():
    assert frappe.get_meta("Document").has_field("preview_attachment")
    with TemporaryDirectory() as directory:
        path = Path(directory, "DMS upgrade native.pdf")
        with pikepdf.new() as pdf:
            pdf.add_blank_page()
            pdf.save(path)
        uploaded = ingest_file(path)
        return dict(document=uploaded["docname"], version=uploaded["version_name"],
                    checksum=hashlib.sha256(path.read_bytes()).hexdigest())


def verify(expected):
    assert "dinext_dms" not in frappe.get_installed_apps()
    meta = frappe.get_meta("Document")
    assert meta.has_field("review_date") and meta.has_field("expiry_date")
    assert not meta.has_field("preview_attachment")
    document = frappe.get_doc("Document", expected["document"])
    version, = document.versions
    assert version.name == expected["version"] and version.file_checksum == expected["checksum"]
    assert hashlib.sha256(read_file_bytes(version.attachment)).hexdigest() == expected["checksum"]
    result = console.get_documents(include_meta=1)
    assert len(result["documents"]) == 1 and result["total"] == 1, sorted(result)
    assert result["documents"][0]["name"] == expected["document"]


if __name__ == "__main__":
    action, site, state_path, checkout = sys.argv[1:]
    assert Path(document_management.__file__).resolve().parents[1] == Path(checkout).resolve()
    root = Path.cwd()
    os.chdir(root / "sites")
    frappe.init(site=site, sites_path=str(root / "sites"))
    frappe.connect()
    try:
        frappe.set_user("Administrator")
        frappe.local.form_dict = frappe._dict()
        state = Path(state_path)
        if action == "seed":
            state.write_text(json.dumps(seed()))
            frappe.db.commit()
        else:
            verify(json.loads(state.read_text()))
        print(f"Standalone upgrade {action} passed.")
    finally:
        frappe.destroy()
