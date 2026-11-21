import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import frappe

from dinext_dms import storage


class TestRevisionStorage(unittest.TestCase):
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
