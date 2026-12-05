import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import frappe
import numpy as np
from frappe.tests.utils import FrappeTestCase

from dinext_dms import chat, semantic
from dinext_dms import constants as c
from dinext_dms.rag_config import ChatConfig, EmbeddingConfig
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, COMPANY, READER, RESTRICTED, seed
from dinext_dms.tests.test_native_features import make_revision, register


class TestDocumentChat(FrappeTestCase):
    def setUp(self):
        super().setUp()
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        self.enterContext(patch("frappe.enqueue"))
        self.enterContext(patch.object(semantic, "configured", return_value=True))
        self.embedding_config = EmbeddingConfig(
            endpoint="https://synthetic.invalid/v1", document_model="synthetic-document", query_model="synthetic-query",
        )
        self.enterContext(patch.object(semantic, "get_config", return_value=self.embedding_config))
        self.enterContext(patch.object(chat, "get_chat_config", return_value=ChatConfig(chat_model="synthetic-chat")))
        self.enterContext(patch.object(chat, "_fresh", side_effect=frappe.set_user))
        self.embed = self.enterContext(patch.object(semantic, "embed", side_effect=self.vectors))
        self.complete = self.enterContext(patch.object(chat, "complete", return_value="Synthetic answer [SOURCE 1]"))
        directory = self.enterContext(TemporaryDirectory())
        site_path = frappe.get_site_path

        def get_path(*parts):
            if len(parts) >= 2 and parts[0] == "private" and parts[1] in {
                "dinext_dms_semantic", "dinext_dms", "dinext_dms_search",
            }:
                return str(Path(directory, *parts))
            return site_path(*parts)

        self.enterContext(patch.object(frappe, "get_site_path", side_effect=get_path))
        self.filters = {"company": COMPANY, "category": ARCHIVE_CATEGORY}

    @staticmethod
    def vectors(texts, config, *, before_send=None, query=False):
        if before_send:
            for _ in texts:
                before_send()
        return np.array([[1, 0] for text in texts], dtype="float32")

    def published(self, text, document=None):
        frappe.set_user("Administrator")
        row = make_revision(document=document, content=text.encode())
        frappe.db.set_value(c.VERSION, row.source_version_id, "ocr_content", text)
        register(row)
        self.assertTrue(semantic.index_revision(row.name))
        return row

    def turn(self, session, query):
        turn = chat.ask_question(session, query)
        chat.generate_answer(turn["message"], turn["user_message"], frappe.session.user)
        return turn["message"]

    def test_chat_uses_only_readable_text_when_no_semantic_chunks_are_available(self):
        allowed = self.published("The synthetic zircon ledger contains teal.")
        hidden = self.published("The synthetic zircon ledger contains a withheld teal marker.")
        outside = self.published("The synthetic zircon ledger contains a green marker.")
        self.embed.reset_mock()
        frappe.db.set_value(c.DOCUMENT, hidden.document, "only_me", 1)
        frappe.set_user(READER)
        new_index = replace(self.embedding_config, endpoint="https://new-vectors.invalid/v1")
        for semantic_enabled in (False, True):
            with (
                self.subTest(semantic_enabled=semantic_enabled),
                patch.object(semantic, "configured", return_value=semantic_enabled),
                patch.object(semantic, "get_config", return_value=new_index),
            ):
                session = chat.open_session(filters={**self.filters, "query": "teal"})["session"]
                answer = chat.get_message(self.turn(session, "What does the zircon ledger contain?"))
            self.assertEqual([ref["revision"] for ref in answer["references"]], [allowed.name])
            prompt = json.dumps(self.complete.call_args.args[0])
            self.assertIn("contains teal", prompt)
            self.assertNotIn("withheld teal marker", prompt)
            self.assertNotIn(outside.name, prompt)
        self.embed.assert_not_called()

    def test_endpoint_rotation_excludes_old_vectors_until_revision_is_rebuilt(self):
        row = self.published("Unique synthetic cobalt vector")
        self.assertTrue(semantic.index_status(self.embedding_config)["valid"])
        changed = replace(self.embedding_config, endpoint="https://replacement.invalid/v1")
        with patch.object(semantic, "get_config", return_value=changed):
            self.assertFalse(semantic.index_status(changed)["valid"])
            self.assertEqual(semantic.search("cobalt", filters=self.filters)["results"], [])
            self.assertTrue(semantic.index_revision(row.name))
            self.assertTrue(semantic.index_status(changed)["valid"])
            self.assertEqual([result["revision"] for result in semantic.search("cobalt", filters=self.filters)["results"]],
                             [row.name])

    def test_effective_turn_and_title_disappear_when_superseded(self):
        first = self.published("FY synthetic v1 private passage")
        frappe.set_user(READER)
        session = chat.open_session(filters=self.filters)["session"]
        message = self.turn(session, "Synthetic v1 private question")
        self.assertEqual(chat.get_message(message)["references"][0]["revision"], first.name)
        chat.rename_session(session, "private v1 title")
        self.assertIn("private v1 title", json.dumps(chat.list_sessions(), default=str))
        second = self.published("FY synthetic v2 current passage", first.document)
        frappe.set_user(READER)
        self.assertEqual(chat.get_message(message)["content"], "")
        self.assertNotIn("private", json.dumps(chat.get_session(session), default=str))
        self.assertNotIn("private v1 title", json.dumps(chat.list_sessions(), default=str))
        other = self.turn(session, "Fresh question")
        self.assertEqual(chat.get_message(other)["references"][0]["revision"], second.name)
        prompt = json.dumps(self.complete.call_args.args[0])
        self.assertIn("v2 current passage", prompt)
        self.assertNotIn("v1 private", prompt)
        results = semantic.search("Synthetic", filters=self.filters)["results"]
        ids = [item["revision"] for item in results]
        self.assertIn(second.name, ids)
        self.assertNotIn(first.name, ids)
        historical = chat.open_session(first.document, first.name)["session"]
        pinned_answer = self.turn(historical, "Question for the historical revision")
        self.assertEqual(chat.get_message(pinned_answer)["references"][0]["revision"], first.name)
        self.assertNotIn("v2 current passage", json.dumps(self.complete.call_args.args[0]))
        frappe.set_user(RESTRICTED)
        self.assertEqual(semantic.search("Synthetic", filters=self.filters)["results"], [])
        with self.assertRaises(frappe.PermissionError):
            chat.get_message(other)

    def test_reader_chat_and_excerpt_use_v1_while_v2_is_under_review(self):
        from dinext_common.workflow_approval.api import vote

        from document_management.frappe_document_management.utils import ocr_worker

        from dinext_dms import approvals, catalog, processing
        from dinext_dms.ingestion import ingest
        from dinext_dms.tests.fixtures import AUTHOR, CONTROLLED_CATEGORY, REVIEWER_1, REVIEWER_2
        from dinext_dms.tests.test_managed_ocr import COVER, SCAN, sample_pdf

        seed(with_workflow=True)
        frappe.set_user(AUTHOR)
        first = ingest(
            title="Synthetic public edition", operation_id=frappe.generate_hash(length=22), filename="inspection.pdf",
            content=sample_pdf((COVER, False), (SCAN, True)), company=COMPANY, category=CONTROLLED_CATEGORY,
            management_mode=c.CONTROLLED,
        )
        config = ocr_worker.OCRConfig("auto", "auto", "eng", 1)
        with patch.object(ocr_worker, "_ocr_config", return_value=config), patch.object(frappe.db, "commit"):
            processing.process_version(first.document, first.source_version_id)
        self.assertEqual(frappe.db.get_value(c.VERSION, first.source_version_id, "ocr_content"), COVER + "\f" + SCAN)

        def vectors_for_scan(texts, config, *, before_send, query=False):
            for text in texts:
                before_send()
            return np.asarray([[1, 0] if "cobalt" in text.lower() else [0, 1] for text in texts], dtype="float32")

        self.embed.side_effect = vectors_for_scan
        approvals.request_review(first.name, frappe.generate_hash(length=22))
        for approver in (REVIEWER_1, REVIEWER_2):
            frappe.set_user(approver)
            task = frappe.db.get_value("Workflow Task", {
                "reference_doctype": c.REVISION, "reference_name": first.name, "approver": approver, "status": "Working",
            })
            self.assertTrue(task)
            vote(task, action=c.APPROVE_ACTION, request_id=frappe.generate_hash(length=22), comment="Chat test")
        frappe.set_user("Administrator")
        self.assertTrue(semantic.index_revision(first.name))
        frappe.set_user(AUTHOR)
        pending = make_revision(c.CONTROLLED, document=first.document, content=b"Synthetic withheld revision")
        frappe.db.set_value(c.VERSION, pending.source_version_id, "ocr_content", "Synthetic withheld revision")
        self.assertEqual(approvals.request_review(pending.name, frappe.generate_hash(length=22)).workflow_state, c.PENDING)
        self.assertFalse(semantic.index_revision(pending.name))

        frappe.set_user(READER)
        filters = {"company": COMPANY, "category": CONTROLLED_CATEGORY}
        hits = catalog.list_documents(**filters, query='"cobalt ledger" -withheld')["items"]
        self.assertTrue(any(row["name"] == first.name and "cobalt ledger" in row["snippet"] for row in hits))
        self.assertFalse(any(row["document"] == first.document for row in catalog.list_documents(
            **filters, query="withheld"
        )["items"]))
        session = chat.open_session(filters=filters)["session"]
        result = semantic.search("cobalt", filters=filters)["results"]
        self.assertEqual([(hit["revision"], hit["page"]) for hit in result], [(first.name, 2)])
        answer = chat.get_message(self.turn(session, "What does the cobalt ledger say?"))
        self.assertEqual([(ref["revision"], ref["page"]) for ref in answer["references"]], [(first.name, 2)])
        payload = json.dumps([answer, self.complete.call_args.args[0]])
        self.assertNotIn(pending.name, payload)
        self.assertNotIn("withheld revision", payload)
        self.assertIn(SCAN, payload)

    def test_pinned_working_revision_never_enters_general_index(self):
        row = make_revision()
        self.assertFalse(semantic.index_revision(row.name))
        session = chat.open_session(row.document, row.name)["session"]
        message = self.turn(session, "Draft question")
        ref = chat.get_message(message)["references"][0]
        self.assertTrue(ref["url"].endswith("/" + row.name))
        self.assertEqual(semantic.search("Draft", filters=self.filters)["results"], [])
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            chat.open_session(row.document, row.name)
        frappe.set_user("Administrator")
        frappe.db.set_value(c.DOCUMENT, row.document, "is_deleted", 1)
        self.assertNotIn(session, json.dumps(chat.list_sessions(), default=str))
        with self.assertRaises(frappe.PermissionError):
            chat.get_session(session)
        with self.assertRaises(frappe.PermissionError):
            chat.get_message(message)

    def test_revoking_an_uncited_source_hides_the_entire_answer(self):
        first = self.published("Synthetic first source")
        second = self.published("Synthetic second source")
        frappe.set_user(READER)
        session = chat.open_session(filters=self.filters)["session"]
        message = self.turn(session, "Use both synthetic documents.")
        reference = chat.get_message(message)["references"][0]
        uncited = first if reference["revision"] == second.name else second
        frappe.db.set_value(c.DOCUMENT, uncited.document, "is_deleted", 1)
        self.assertFalse(chat.get_message(message)["content"])
        self.assertNotIn("Synthetic answer", json.dumps(chat.get_session(session), default=str))

    def test_revision_changed_during_generation_cancels_answer(self):
        first = self.published("Synthetic withdrawn passage")
        frappe.set_user(READER)
        session = chat.open_session(filters=self.filters)["session"]

        def change_effective(messages, config, *, before_send):
            before_send()
            frappe.db.set_value(c.DOCUMENT, first.document, c.EFFECTIVE, None)
            return "This answer must stay private [SOURCE 1]"

        self.complete.side_effect = change_effective
        message = self.turn(session, "Question for withdrawn revision")
        self.assertEqual(chat.get_message(message)["status"], "Cancelled")
        self.assertNotIn("withdrawn", json.dumps(chat.get_session(session), default=str))
