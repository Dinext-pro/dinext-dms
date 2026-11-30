from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
import numpy as np

from dinext_dms import chat, constants as c, semantic


class TestSemanticOCRFreshness(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(frappe, "local", SimpleNamespace(site="ocr.test")))
        self.enterContext(patch.object(frappe, "session", frappe._dict(user="reader@example.test")))
        self.enterContext(patch.object(frappe, "get_site_path", side_effect=lambda *parts: str(Path(directory, *parts))))
        self.parent = frappe._dict(name="DMS-1", **{c.OWNER_FIELD: c.PROVIDER, c.EFFECTIVE: "REV-1"})
        self.revision = frappe._dict(
            name="REV-1", document="DMS-1", title="Inspection", revision_number=1, sealed_at="2026-11-29",
            workflow_state=c.SUBMITTED, docstatus=1, source_version_id="VERSION-1", original_file="file", original_sha256="hash",
        )
        self.enterContext(patch.object(
            frappe, "get_doc", side_effect=lambda doctype, *args, **kwargs: self.parent if doctype == c.DOCUMENT else self.revision,
        ))
        version = frappe._dict(file_checksum="hash", original_id="file", ocr_content="obsolete OCR")
        self.enterContext(patch.object(frappe, "db", Mock(get_value=Mock(return_value=version))))
        for check in ("can_read_ocr", "document_allowed", "revision_allowed"):
            self.enterContext(patch.object(semantic, check, return_value=True))
        self.config = SimpleNamespace(document_model="doc", query_model="query", chunk_size=128, chunk_overlap=12)

    def binding(self, *, effective=True):
        return semantic.binding("DMS-1", "REV-1", effective=effective)

    def insert_chunk(self, source, text, *, legacy=False):
        signature = semantic._signature(self.config)
        if not legacy:
            signature += ":" + source["text_snapshot"]
        with closing(semantic._index()) as database, database:
            database.execute(
                "INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?)",
                ("ocr.test", "DMS-1", "REV-1", "hash", signature, 0, 1, text, np.ones(1, dtype="float32").tobytes()),
            )

    def test_correction_hides_unsigned_and_old_signed_chunks_until_reindexed(self):
        original = self.binding()
        self.insert_chunk(original, "legacy excerpt", legacy=True)
        self.assertEqual([row[2] for row in semantic._rows([original], self.config)], ["legacy excerpt"])
        self.insert_chunk(original, "obsolete signed excerpt")
        self.revision.current_field_values = '{"ocr_content":"corrected OCR"}'
        corrected = self.binding()
        self.assertNotEqual(original["text_snapshot"], corrected["text_snapshot"])
        self.assertEqual(list(semantic._rows([corrected], self.config)), [])
        self.insert_chunk(corrected, "corrected excerpt")
        self.assertEqual([row[2] for row in semantic._rows([corrected], self.config)], ["corrected excerpt"])

    def test_chat_source_snapshot_expires_but_pin_can_rebind(self):
        original = self.binding(effective=False)
        saved, = chat._sources([original, original])
        legacy = {key: value for key, value in saved.items() if key != "text_snapshot"}
        self.assertTrue(semantic.readable(legacy))
        self.assertTrue(semantic.readable(saved))
        self.revision.current_field_values = '{"ocr_content":""}'
        self.assertFalse(semantic.readable(legacy))
        self.assertFalse(semantic.readable(saved))
        corrected = chat._live_pin(original)
        self.assertTrue(semantic.readable(corrected))
        self.assertNotEqual(saved["text_snapshot"], corrected["text_snapshot"])
