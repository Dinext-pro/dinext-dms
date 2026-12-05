from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import frappe

from dinext_dms import ingestion, portability, storage


def raise_error(message, exc=frappe.ValidationError, **kwargs):
    raise exc(message)


class TestConfigurableFiles(TestCase):
    def test_upload_uses_the_site_limit(self):
        with (
            patch.object(frappe, "get_system_settings", return_value=1),
            patch.object(frappe, "throw", raise_error),
        ):
            ingestion.validate_upload("note.txt", b"x" * 1024 * 1024)
            with self.assertRaises(frappe.ValidationError):
                ingestion.validate_upload("note.txt", b"x" * (1024 * 1024 + 1))

    def test_original_checks_its_recorded_size_after_a_limit_change(self):
        with (
            TemporaryDirectory() as directory,
            patch.object(frappe, "get_site_path", side_effect=lambda *parts: str(Path(directory, *parts))),
            patch.object(storage.file_crypto, "encrypt_path_at_rest"),
            patch.object(frappe, "get_system_settings", return_value=2),
        ):
            original = b"x" * (1024 * 1024 + 1)
            checksum = storage.write_blob("old-version", "original", original)
            with patch.object(frappe, "get_system_settings", return_value=1):
                self.assertEqual(
                    storage.read_blob("old-version", "original", checksum, expected_size=len(original)), original
                )
                with self.assertRaises(frappe.ValidationError):
                    storage.read_blob("old-version", "original", checksum, expected_size=len(original) - 1)

    def test_export_uses_stock_retention_and_zero_disables_cleaning(self):
        with (
            TemporaryDirectory() as directory,
            patch.object(portability, "_package_root", return_value=Path(directory)),
            patch.object(portability, "_actor", return_value="desk-user"),
            patch.object(frappe, "get_cached_value", return_value=3),
            patch.object(portability, "get_expiry_in_seconds", return_value=60),
            patch.object(portability.time, "time", return_value=10000),
            patch.object(frappe, "throw", raise_error),
        ):
            with portability._new_package("export") as (key, path, meta):
                self.assertEqual(portability._package_expiry(path, meta), 20800)
            with patch.object(portability.time, "time", return_value=20801):
                with patch.object(frappe, "get_cached_value", return_value=0):
                    self.assertIsNone(portability._package_expiry(path, meta))
                    portability.cleanup_expired_packages()
                    self.assertTrue(path.exists())
                    self.assertEqual(portability._get_package(key, "export")[0], path)
                with self.assertRaises(frappe.PermissionError):
                    portability._get_package(key, "export")
                portability.cleanup_expired_packages()
                self.assertFalse(path.exists())

    def test_import_preview_is_scoped_to_preparing_session(self):
        with (
            TemporaryDirectory() as directory,
            patch.object(portability, "_package_root", return_value=Path(directory)),
            patch.object(portability, "_actor", return_value="desk-user"),
            patch.object(frappe, "session", frappe._dict(sid="session-one", user="desk-user")),
            patch.object(portability, "get_expiry_in_seconds", return_value=60),
            patch.object(frappe, "throw", raise_error),
        ):
            with portability._new_package("import") as (key, path, _meta):
                self.assertTrue(path.exists())
            self.assertEqual(portability._get_package(key, "import")[0], path)
            for sid in ("session-two", "desk-user", "Guest", None):
                with self.subTest(sid=sid), patch.dict(frappe.session, sid=sid):
                    with self.assertRaises(frappe.PermissionError):
                        portability._get_package(key, "import")
