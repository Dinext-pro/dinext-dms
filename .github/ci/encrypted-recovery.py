"""Check the synthetic recovery original and restore its site key without logging it."""

import hashlib
import json
import os
import sys
from pathlib import Path

import frappe
from frappe.installer import update_site_config

from dinext_dms import constants
from dinext_dms.revisions import read_original
from dinext_dms.storage import _blob_path


def restore_key(backup_config):
    key = json.loads(backup_config.read_text())["encryption_key"]
    if not isinstance(key, str) or not key:
        raise ValueError("The backup has no site encryption key.")
    config = Path(frappe.get_site_path("site_config.json"))
    before = json.loads(config.read_text())
    update_site_config("encryption_key", key)
    if json.loads(config.read_text()) != {**before, "encryption_key": key}:
        raise RuntimeError("Other restored site settings changed while restoring the key.")


def verify_original(name):
    expected = b"Dinext DMS recovery fixture"
    digest = hashlib.sha256(expected).hexdigest()
    revision = frappe.get_doc(constants.REVISION, name)
    if not revision.sealed_at or revision.original_sha256 != digest:
        raise AssertionError("The sealed recovery revision has the wrong checksum.")
    path = _blob_path(revision.source_version_id, "original", digest)
    magic = b"FDMENC2\n"
    with path.open("rb") as stream:
        if stream.read(len(magic)) != magic:
            raise AssertionError("The recovery original is not stored as FDMENC2.")
    if read_original(revision) != ("recovery.txt", expected):
        raise AssertionError("The decrypted recovery original differs from the fixture.")
    print(json.dumps({"format": "FDMENC2", "sha256": digest}))


if __name__ == "__main__":
    action, site, argument = sys.argv[1:]
    backup = Path(argument).resolve() if action == "restore-key" else None
    os.chdir("sites")
    frappe.init(site=site, sites_path=os.getcwd())
    try:
        if action == "restore-key":
            restore_key(backup)
        elif action == "verify":
            frappe.connect()
            frappe.set_user("Administrator")
            verify_original(argument)
        else:
            raise ValueError("Expected restore-key or verify.")
    finally:
        frappe.destroy()
