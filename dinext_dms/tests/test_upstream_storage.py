import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet

from dinext_dms import storage
from document_management.frappe_document_management.utils import file_crypto


class TestPrivateRevisionEncryption(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for mock in (
            patch.object(storage.frappe, "get_site_path", side_effect=lambda *parts: str(self.root.joinpath(*parts))),
            patch.object(file_crypto, "get_encryption_key", return_value=Fernet.generate_key().decode()),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_encrypt_new_original_and_preview_and_read_legacy_files(self):
        content = b"revision contents\n" * 90000
        expected = hashlib.sha256(content).hexdigest()
        for kind in ("original", "preview"):
            with self.subTest(kind=kind):
                with patch.object(file_crypto, "file_encryption_enabled", return_value=False):
                    self.assertEqual(storage.write_blob("old", kind, content), expected)
                with patch.object(file_crypto, "file_encryption_enabled", return_value=True):
                    self.assertEqual(storage.write_blob("new", kind, content), expected)
                    path = storage._blob_path("new", kind, expected)
                    self.assertTrue(file_crypto.is_encrypted_path(path))
                    self.assertEqual(storage.read_blob("old", kind, expected), content)
                    self.assertEqual(storage.read_blob("new", kind, expected), content)
                    self.assertEqual(storage.write_blob("new", kind, content), expected)

    def test_input_with_native_magic_is_valid_plaintext(self):
        content = file_crypto.MAGIC + b"the rest of this uploaded text is plaintext"
        with patch.object(file_crypto, "file_encryption_enabled", return_value=False):
            digest = storage.write_blob("old", "original", content)
        self.assertEqual(storage.read_verified_blob("old", "original", digest), (content, False))
        with patch.object(file_crypto, "file_encryption_enabled", return_value=True):
            storage.write_blob("new", "original", content)
        self.assertNotEqual(storage._blob_path("new", "original", digest).read_bytes(), content)
        self.assertEqual(storage.read_blob("new", "original", digest), content)

    def test_reader_uses_one_file_during_atomic_replacement(self):
        content = b"approved data before the background rewrite"
        with patch.object(file_crypto, "file_encryption_enabled", return_value=True):
            digest = storage.write_blob("version", "original", content)
        path = storage._blob_path("version", "original", digest)
        decoder = file_crypto.iter_decrypted_stream

        def replace_after_open(stream):
            replacement = path.with_suffix(".next")
            replacement.write_bytes(b"another inode")
            replacement.replace(path)
            return decoder(stream)

        with patch.object(file_crypto, "iter_decrypted_stream", side_effect=replace_after_open):
            self.assertEqual(storage.read_verified_blob("version", "original", digest), (content, True))
