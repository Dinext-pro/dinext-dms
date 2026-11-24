from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from dinext_dms import constants as c


class TestEffectiveSearch(TestCase):
    def setUp(self):
        from dinext_dms import search

        self.search = search
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(frappe, "local", SimpleNamespace(site="search.test")))
        self.enterContext(
            patch.object(frappe, "get_site_path", side_effect=lambda *parts: str(Path(directory, *parts)))
        )
        self.effective = "REV-1"
        self.revisions = {
            "REV-1": self.revision("approved needle", "original-one"),
            "REV-2": self.revision("successor term", "original-two"),
        }
        self.originals = {
            "original-one": frappe._dict(file_checksum="original-one", ocr_content="first OCR phrase"),
            "original-two": frappe._dict(file_checksum="original-two", ocr_content="next OCR phrase"),
        }
        db = Mock()
        db.get_value.side_effect = self.get_value
        self.enterContext(patch.object(frappe, "db", new=db))

    def revision(self, title, source):
        return frappe._dict(
            document="DOC-1",
            title=title,
            document_number="DNX-001",
            workflow_state=c.APPROVED,
            sealed_at="2026-11-18",
            source_version_id=source,
            original_sha256=source,
        )

    def get_value(self, doctype, name, fields, **kwargs):
        if doctype == c.REVISION:
            return self.revisions.get(name)
        if doctype == c.DOCUMENT:
            if fields == c.EFFECTIVE:
                return self.effective
            return frappe._dict({c.EFFECTIVE: self.effective, "is_deleted": 0, c.OWNER_FIELD: c.PROVIDER})
        if doctype == c.VERSION:
            return self.originals.get(name["name"])
        raise AssertionError(doctype)

    def test_candidates_expose_only_live_verification_fields(self):
        self.assertTrue(self.search.index_revision("REV-1"))
        self.assertEqual(
            self.search.candidate_revisions("first OCR"),
            [{"document": "DOC-1", "revision": "REV-1", "original_sha256": "original-one"}],
        )

    def test_late_index_job_cannot_reintroduce_a_previous_revision(self):
        self.assertTrue(self.search.index_revision("REV-1"))
        self.effective = "REV-2"
        self.assertTrue(self.search.index_revision("REV-2"))
        self.assertFalse(self.search.index_revision("REV-1"))

        self.assertEqual(self.search.candidate_revisions("needle"), [])
        self.assertEqual(
            self.search.candidate_revisions("successor"),
            [{"document": "DOC-1", "revision": "REV-2", "original_sha256": "original-two"}],
        )

    def test_checksum_mismatch_does_not_enter_the_index(self):
        self.originals["original-one"].file_checksum = "changed"
        self.assertFalse(self.search.index_revision("REV-1"))
        self.assertEqual(self.search.candidate_revisions("needle"), [])

    def test_ocr_completion_for_a_working_version_does_not_index_it(self):
        self.assertFalse(self.search.index_processed_version("DOC-1", "original-two"))
        self.assertEqual(self.search.candidate_revisions("next OCR"), [])
