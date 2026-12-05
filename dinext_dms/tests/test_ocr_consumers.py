from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
import numpy as np

from dinext_dms import chat, constants as c, semantic
from dinext_dms.rag_config import EmbeddingConfig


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
        self.version = frappe._dict(file_checksum="hash", original_id="file", ocr_content="obsolete OCR")
        self.enterContext(patch.object(frappe, "db", Mock(get_value=Mock(return_value=self.version))))
        for check in ("can_read_ocr", "document_allowed", "revision_allowed"):
            self.enterContext(patch.object(semantic, check, return_value=True))
        self.config = EmbeddingConfig(endpoint="https://vectors.invalid/v1", document_model="doc", query_model="query",
                                      chunk_size=128, chunk_overlap=12, min_semantic_score=0.1)

    def binding(self, *, effective=True):
        return semantic.binding("DMS-1", "REV-1", effective=effective)

    def insert_chunk(self, source, text, *, legacy=False):
        signature = semantic._signature(self.config)
        if not legacy:
            signature += ":" + source["text_snapshot"]
        with closing(semantic._index()) as database, database:
            database.execute(
                "INSERT INTO chunks VALUES (?,?,?,?,?,?,?,?,?)",
                ("ocr.test", "DMS-1", "REV-1", "hash", signature, 0, 0, text, np.ones(1, dtype="float32").tobytes()),
            )

    def test_correction_hides_unsigned_and_old_signed_chunks_until_reindexed(self):
        original = self.binding()
        self.insert_chunk(original, "obsolete OCR", legacy=True)
        self.assertEqual(list(semantic._rows([original], self.config)), [])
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

    def test_regenerated_ocr_hides_legacy_chunks_before_a_new_signed_index_is_ready(self):
        self.insert_chunk(self.binding(), "obsolete OCR", legacy=True)
        self.version.ocr_content = "fresh image transcript"
        self.assertEqual(list(semantic._rows([self.binding()], self.config)), [])

    def setup_index_jobs(self, **changes):
        self.enterContext(patch.object(semantic, "configured", return_value=True))
        self.current_config = self.config
        self.new_config = SimpleNamespace(**{**vars(self.config), **changes})
        self.enterContext(patch.object(semantic, "get_config", side_effect=lambda: self.current_config))
        self.enterContext(patch.object(semantic, "version_content", side_effect=lambda *args: {
            "checksum": self.version.file_checksum, "text": self.version.ocr_content,
        }))

    def verify_model_change(self, *, new_finishes_first, **changes):
        self.setup_index_jobs(**changes)

        def vector(texts, config, *, before_send, query=False):
            before_send()
            if config == self.config and not query:
                self.current_config = self.new_config
                if new_finishes_first:
                    self.assertTrue(semantic.index_revision("REV-1"))
            direction = [1, 0] if config == self.config else [0, 1]
            return np.asarray([direction for _ in texts], dtype="float32")

        self.enterContext(patch.object(semantic, "embed", side_effect=vector))
        self.version.ocr_content = "Synthetic cobalt ledger 417"
        semantic.index_revision("REV-1")
        if not new_finishes_first:
            self.assertTrue(semantic.index_revision("REV-1"))
        result = semantic.retrieve("cobalt", {}, pinned=self.binding())
        self.assertEqual([(row["revision"], row["content"], row["score"]) for row in result],
                         [("REV-1", "Synthetic cobalt ledger 417", 1.0)])

    def test_new_model_remains_searchable_when_the_old_job_finishes_last(self):
        for changes in ({"document_model": "new-doc", "query_model": "new-query"},
                        {"chunk_size": 100}, {"chunk_overlap": 5}):
            with self.subTest(changes=changes):
                self.verify_model_change(new_finishes_first=True, **changes)

    def test_new_model_remains_searchable_when_the_new_job_finishes_last(self):
        self.verify_model_change(new_finishes_first=False, document_model="new-doc", query_model="new-query")

    def test_revoked_read_during_last_embedding_prevents_publication(self):
        self.setup_index_jobs()
        def revoke(texts, config, *, before_send):
            before_send()
            semantic.revision_allowed.return_value = False
            return np.ones((len(texts), 1), dtype="float32")

        with patch.object(semantic, "embed", side_effect=revoke):
            self.assertFalse(semantic.index_revision("REV-1"))
        semantic.revision_allowed.return_value = True
        self.assertEqual(list(semantic._rows([self.binding()], self.config)), [])

    def test_changed_effective_revision_during_embedding_prevents_publication(self):
        self.setup_index_jobs()
        def replace(texts, config, *, before_send):
            before_send()
            self.parent[c.EFFECTIVE] = "REV-2"
            return np.ones((len(texts), 1), dtype="float32")

        original = self.binding()
        with patch.object(semantic, "embed", side_effect=replace):
            self.assertFalse(semantic.index_revision("REV-1"))
        self.assertFalse(semantic.readable(original))
        self.assertEqual(list(semantic._rows([original], self.config)), [])

    def test_correction_during_embedding_keeps_the_index_of_the_corrected_revision(self):
        self.setup_index_jobs()

        def correct(texts, config, *, before_send):
            before_send()
            if not self.revision.current_field_values:
                self.revision.current_field_values = '{"ocr_content":"verified transcription"}'
                self.assertTrue(semantic.index_revision("REV-1"))
            return np.ones((len(texts), 1), dtype="float32")

        with patch.object(semantic, "embed", side_effect=correct):
            self.assertFalse(semantic.index_revision("REV-1"))
        self.assertEqual([row[2] for row in semantic._rows([self.binding()], self.config)], ["verified transcription"])
