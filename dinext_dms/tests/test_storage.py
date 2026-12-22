import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from dinext_dms import storage


class TestRevisionStorage(unittest.TestCase):
    def test_version_lookup_uses_only_the_protected_child_table(self):
        sha256 = hashlib.sha256(b"Edition contents").hexdigest()
        attachment = "/api/method/dinext_dms.api.read_revision?source_version_id=managed&representation=original"
        content_fields = {
            "attachment": attachment, "custom_dinext_file_name": "edition.txt", "custom_dinext_file_sha256": sha256,
            "file_size": len(b"Edition contents"), "ocr_status": "Completed", "ocr_content": "Edition contents",
            "preview_status": "Completed", "preview_checksum": None,
        }
        rows = {
            "managed": {"parenttype": "Document", "parentfield": "custom_dinext_versions", "parent": "DOC-1"},
            "standalone": {"parenttype": "Document", "parentfield": "versions", "parent": "DOC-1"},
            "unrelated": {"parenttype": "Other", "parentfield": "custom_dinext_versions", "parent": "DOC-1"},
            "other-document": {"parenttype": "Document", "parentfield": "custom_dinext_versions", "parent": "DOC-2"},
        }

        def get_value(doctype, filters, fields, **kwargs):
            for name, row in rows.items():
                values = {"name": name, **row, **content_fields}
                if doctype == "Document Version" and all(values.get(key) == value for key, value in filters.items()):
                    result = frappe._dict()
                    for field in fields:
                        original, _, alias = field.partition(" as ")
                        result[alias or original] = values.get(original)
                    return result
            return None

        with (
            patch.object(frappe, "db", SimpleNamespace(get_value=get_value)),
            patch.object(storage, "_", lambda message: message),
        ):
            version = storage.version_for("DOC-1", "managed")
            self.assertEqual((version.name, version.file_name, version.file_checksum, version.original_id),
                             ("managed", "edition.txt", sha256, attachment))
            for name in ("standalone", "unrelated", "other-document"):
                with self.subTest(name=name), self.assertRaises(frappe.DoesNotExistError):
                    storage.version_for("DOC-1", name)

    def test_preserves_original_in_distinct_version_contexts(self):
        data = b"same document contents"
        sha256 = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as directory, patch.object(
            frappe, "get_site_path", side_effect=lambda *parts: str(Path(directory, *parts))
        ):
            self.assertEqual(storage.write_blob("version-one", "original", data), sha256)
            self.assertEqual(storage.write_blob("version-one", "original", data), sha256)
            self.assertEqual(storage.write_blob("version-two", "original", data), sha256)
            self.assertEqual(storage.read_blob("version-one", "original", sha256), data)
            self.assertEqual(len(list(Path(directory).rglob(f"original-{sha256}"))), 2)
            self.assertFalse(Path(directory, "private", "files").exists())

    @patch.object(storage, "_", lambda message: message)
    def test_rejects_an_invalid_digest_or_modified_content(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            frappe, "get_site_path", side_effect=lambda *parts: str(Path(directory, *parts))
        ):
            sha256 = storage.write_blob("version-one", "original", b"original")
            next(Path(directory).rglob(f"original-{sha256}")).write_bytes(b"modified")
            with self.assertRaises(frappe.ValidationError):
                storage.read_blob("version-one", "original", sha256)
            with self.assertRaises(frappe.ValidationError):
                storage.read_blob("version-one", "original", "../" * 21)
