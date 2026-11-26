import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import frappe
import numpy as np
from frappe.tests.utils import FrappeTestCase

from dinext_dms import chat, constants as c, semantic
from dinext_dms.rag_config import Config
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
        config = Config("synthetic", "synthetic-chat", "synthetic-document", "synthetic-query")
        for module in [semantic, chat]:
            self.enterContext(patch.object(module, "get_config", return_value=config))
        self.enterContext(patch.object(chat, "_fresh", side_effect=frappe.set_user))
        self.embed = self.enterContext(patch.object(semantic, "embed", side_effect=self.vectors))
        self.complete = self.enterContext(patch.object(chat, "complete", return_value="Synthetic answer [SOURCE 1]"))
        directory = self.enterContext(TemporaryDirectory())
        site_path = frappe.get_site_path

        def get_path(*parts):
            if parts[:2] == ("private", "dinext_dms_semantic"):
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

        def change_effective(messages, config):
            frappe.db.set_value(c.DOCUMENT, first.document, c.EFFECTIVE, None)
            return "This answer must stay private [SOURCE 1]"

        self.complete.side_effect = change_effective
        message = self.turn(session, "Question for withdrawn revision")
        self.assertEqual(chat.get_message(message)["status"], "Cancelled")
        self.assertNotIn("withdrawn", json.dumps(chat.get_session(session), default=str))
