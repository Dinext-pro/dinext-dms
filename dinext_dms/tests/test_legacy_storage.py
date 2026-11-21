import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import frappe


class TestLegacyStorage(TestCase):
    def test_read_legacy_blob_checks_the_digest(self):
        from dinext_dms.legacy_storage import _read_legacy_blob

        with TemporaryDirectory() as directory:
            path = Path(directory) / "original"
            path.write_bytes(b"original")
            with self.assertRaises(frappe.ValidationError):
                _read_legacy_blob(path, hashlib.sha256(b"tampered").hexdigest(), 8, 25)

    def test_read_legacy_blob_rejects_a_hardlinked_file(self):
        from dinext_dms.legacy_storage import _read_legacy_blob

        with TemporaryDirectory() as directory:
            path = Path(directory) / "original"
            path.write_bytes(b"original")
            (Path(directory) / "duplicate").hardlink_to(path)
            with self.assertRaises(frappe.ValidationError):
                _read_legacy_blob(path, hashlib.sha256(b"original").hexdigest(), 8, 25)

    def test_read_legacy_blob_rejects_a_symbolic_link(self):
        from dinext_dms.legacy_storage import _read_legacy_blob

        with TemporaryDirectory() as directory:
            path = Path(directory) / "original"
            path.write_bytes(b"original")
            alias = Path(directory) / "alias"
            alias.symlink_to(path)
            with self.assertRaises(frappe.ValidationError):
                _read_legacy_blob(alias, hashlib.sha256(b"original").hexdigest(), 8, 25)


    def test_cleanup_can_resume_after_a_file_reaches_quarantine(self):
        from dinext_dms.legacy_storage import _legacy_source, _read_legacy_blob

        with TemporaryDirectory() as directory:
            source = Path(directory) / "served"
            backup = Path(directory) / "quarantined"
            backup.write_bytes(b"original")
            candidate = _legacy_source(source, backup, verify=True)

            self.assertEqual(
                _read_legacy_blob(candidate, hashlib.sha256(b"original").hexdigest(), 8, 25),
                b"original",
            )
            self.assertFalse(source.exists())

    def test_rejects_url_alias_from_a_file_outside_the_migration(self):
        from dinext_dms.legacy_storage import _check_file_aliases

        original = "/private/files/.frappe-managed/0123456789abcdef0123456789abcdef.txt"
        alias = "https://localhost/private/files/%2efrappe-managed/0123456789abcdef0123456789abcdef.txt"
        rows = [
            frappe._dict(name="original", file_url=original),
            frappe._dict(name="other-file", file_url=alias),
        ]
        with TemporaryDirectory() as directory:
            with (
                patch.object(frappe, "get_all", return_value=rows),
                patch.object(frappe, "get_site_path", side_effect=lambda *parts: str(Path(directory, *parts))),
                self.assertRaises(frappe.ValidationError),
            ):
                _check_file_aliases({original: "original"})
