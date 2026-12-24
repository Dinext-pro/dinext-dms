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
        self.enterContext(patch.object(frappe.utils, "now", return_value="2026-12-15 09:00:00"))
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
            docstatus=1,
            workflow_state=c.APPROVED,
            sealed_at="2026-11-18",
            source_version_id=source,
            original_file=source,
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
            if name.get("attachment") == name.get("name"):
                return self.originals.get(name["name"])
            return None
        raise AssertionError(doctype)

    def test_id_fragments_are_literal_without_ocr(self):
        record = self.revisions["REV-1"]
        record.document = "DOC-2026-0451"
        record.document_number = record.document
        for query in ("c-2026-0451", "026-0451", "0451"):
            with self.subTest(query=query):
                self.assertEqual(
                    self.search.revision_search_excerpt(
                        self.search.TextQuery(query),
                        record,
                        include_content=False,
                    ),
                    record.document,
                )
        for query in ("doc-2026-0452", "026-0452", "0452", "-2026"):
            with self.subTest(query=query):
                self.assertIsNone(
                    self.search.revision_search_excerpt(
                        self.search.TextQuery(query),
                        record,
                        include_content=False,
                    )
                )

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

    def test_quoted_phrase_exclusions_and_typos_use_the_exact_version(self):
        self.originals["original-one"].ocr_content = "Synthetic port inspection, first edition"
        self.assertTrue(self.search.index_revision("REV-1"))
        self.assertEqual(len(self.search.candidate_revisions('"port inspection" -cancelled')), 1)
        self.assertEqual(self.search.candidate_revisions('"inspection port"'), [])
        self.assertEqual(self.search.candidate_revisions('"port inspection" -edition'), [])
        self.assertEqual(len(self.search.candidate_revisions("inspectoin")), 1)

        record = self.revisions["REV-1"]
        record.update(name="REV-1", original_file="original-one")
        candidate = self.search.candidate_revisions("inspection", with_snapshot=True)[0]
        matcher = self.search.TextQuery("inspection")
        self.assertIn(
            "port inspection",
            self.search.revision_search_excerpt(matcher, record, include_content=True, candidate=candidate),
        )
        self.originals["original-one"].ocr_content = "Regenerated page"
        self.assertIsNone(
            self.search.revision_search_excerpt(matcher, record, include_content=True, candidate=candidate)
        )
        self.assertIsNone(
            self.search.revision_search_excerpt(
                self.search.TextQuery("approved -regenerated"), record, include_content=True
            )
        )
        self.assertIsNone(
            self.search.revision_search_excerpt(self.search.TextQuery("page"), record, include_content=False)
        )

    def test_ocr_correction_invalidates_old_index_entry_before_reindex(self):
        record = self.revisions["REV-1"]
        record.update(name="REV-1", original_file="original-one")
        self.originals["original-one"].ocr_content = "obsolete sea freighter"
        self.assertTrue(self.search.index_revision(record.name))
        (obsolete,) = self.search.candidate_revisions("freighter", with_snapshot=True)

        record.current_field_values = '{"ocr_content":"corrected railroad switch"}'
        self.assertIsNone(
            self.search.revision_search_excerpt(
                self.search.TextQuery("freighter"), record, include_content=True, candidate=obsolete
            )
        )
        self.assertIn(
            "railroad switch",
            self.search.revision_search_excerpt(
                self.search.TextQuery("railroad"), record, include_content=True
            ),
        )
        self.assertTrue(self.search.index_revision(record.name))
        self.assertEqual(self.search.candidate_revisions("freighter"), [])
        self.assertEqual(len(self.search.candidate_revisions("railroad")), 1)

    def test_russian_ocr_matches_only_the_current_permitted_revision(self):
        record = self.revisions["REV-1"]
        record.update(name="REV-1", original_file="original-one")
        self.originals["original-one"].ocr_content = "Утверждён порядок продления договоров."
        with (
            patch("dinext_dms.portal_search.active_languages", return_value=("ru",)),
            patch.object(
                frappe,
                "get_all",
                side_effect=[
                    [frappe._dict({"name": "DOC-1", c.EFFECTIVE: "REV-1"})],
                    [],
                ],
            ),
        ):
            self.assertEqual(self.search.rebuild_morphology(), 1)
            candidates = self.search.candidate_revisions("продлением договора", with_snapshot=True)
            self.assertEqual([row["revision"] for row in candidates], ["REV-1"])
            matcher = self.search.TextQuery("продлением договора")
            self.assertIn(
                "продления договоров",
                self.search.revision_search_excerpt(
                    matcher,
                    record,
                    include_content=True,
                    candidate=candidates[0],
                ),
            )
            self.assertIsNone(
                self.search.revision_search_excerpt(
                    matcher,
                    record,
                    include_content=False,
                    candidate=candidates[0],
                )
            )
            self.originals["original-one"].ocr_content = "Новый порядок обслуживания."
            self.assertIsNone(
                self.search.revision_search_excerpt(
                    matcher,
                    record,
                    include_content=True,
                    candidate=candidates[0],
                )
            )

    def test_failed_rebuild_preserves_previous_index_and_respects_removed_profiles(self):
        with (
            patch("dinext_dms.portal_search.active_languages", return_value=("ru",)) as languages,
            patch.object(frappe, "get_all", return_value=[]) as documents,
        ):
            self.search.rebuild_morphology()
            active = self.search.index_state()["active"]
            documents.side_effect = RuntimeError("indexing unavailable")
            with self.assertRaises(RuntimeError):
                self.search.rebuild_morphology(force=True)
            self.assertTrue(self.search.index_state()["failed"])
            self.assertEqual(self.search._active_generation(), active)
            self.assertNotIn("building", self.search.index_state())
            languages.return_value = ("en",)
            self.assertEqual(self.search._active_generation(), self.search.INDEX_GENERATION)

    def test_profile_changed_during_rebuild_does_not_publish_an_obsolete_index(self):
        with (
            patch("dinext_dms.portal_search.active_languages", side_effect=[("ru",), ("en",)]),
            patch.object(frappe, "get_all", return_value=[]),
        ):
            self.search.rebuild_morphology(force=True)
            self.assertNotIn("active", self.search.index_state())
            self.assertNotIn("building", self.search.index_state())

    def test_semantic_provider_checks_ocr_and_revalidates_each_binding(self):
        from dinext_dms import portal_search, semantic

        query = SimpleNamespace(text="contract renewal", literal=False)
        hit = dict(document="DOC-1", revision="REV-1", title="Policy", snippet="Renewal", score=0.85)
        with (
            patch.object(frappe, "session", SimpleNamespace(user="reader")),
            patch("dinext_dms.access.can_use_documents", return_value=True),
            patch("dinext_dms.document_fields.can_read_ocr", return_value=False) as ocr,
            patch.object(semantic, "search", return_value={"results": [hit]}) as model,
            patch.object(semantic, "binding", return_value=None) as binding,
        ):
            self.assertEqual(portal_search.semantic_search(query), [])
            ocr.return_value = True
            self.assertEqual(portal_search.semantic_search(query, source="Task"), [])
            model.assert_not_called()
            self.assertEqual(portal_search.semantic_search(query), [])
            model.assert_called_once_with(query.text, filters={"scope": "effective"}, limit=20)
            binding.assert_called_once_with("DOC-1", "REV-1", effective=True)
            binding.return_value = {"effective": True}
            (row,) = portal_search.semantic_search(query)
            self.assertIn("document=DOC-1&revision=REV-1", row["route"])
