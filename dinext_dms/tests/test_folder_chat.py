"""A scoped conversation keeps its selected File and rechecks each cited revision."""
import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import chat, constants as c, semantic
from dinext_dms.folders import manage_folder
from dinext_dms.rag_config import ChatConfig
from dinext_dms.tests.fixtures import READER, seed
from dinext_dms.tests.test_native_features import make_revision, register
from dinext_dms.versions import version_filters


class TestFolderChat(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        self.folder = manage_folder("create", title="DMS scoped chat " + frappe.generate_hash(length=8))["name"]
        self.child = manage_folder("create", parent=self.folder, title="Nested")["name"]
        self.filters = {"folder_mode": True, "folder": self.folder}

    def test_chat_hides_citations_after_a_move_and_session_after_unmark(self):
        revision = make_revision(field_values={"folder": self.child})
        register(revision)
        frappe.set_user(READER)
        session = chat.open_session(filters=self.filters)["session"]
        scope = json.loads(chat.get_session(session)["session"]["filters_json"])
        self.assertEqual(scope["folder"], self.folder)
        self.assertNotIn("physical_folders", scope)
        self.assertNotIn("folder_creation", scope)
        self.assertNotIn(self.child, str(scope))
        source = semantic.binding(revision.document, revision.name, effective=True)
        message = chat._insert(session, "assistant", "Completed", {
            "text": "Scoped answer", "sources": chat._sources([source]), "references": [],
        })
        self.assertEqual(chat.get_message(message.name)["content"], "Scoped answer")
        # Location is allowed to change on the current edition while its checksum stays the same.
        frappe.db.set_value(c.REVISION, revision.name, "folder", None)
        self.assertTrue(semantic.readable(source))
        self.assertEqual(chat.get_message(message.name)["status"], "Cancelled")
        self.assertNotIn("Scoped answer", str(chat.get_session(session)))
        with self.assertRaises(frappe.PermissionError):
            chat.open_session(revision.document, revision.name, filters=self.filters)
        frappe.set_user("Administrator")
        manage_folder("update", self.folder, is_dms=0)
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            chat.get_session(session)
        self.assertNotIn(session, {row["name"] for row in chat.list_sessions()})
        # A replacement folder can have the same Frappe path and a different creation identity.
        frappe.set_user("Administrator")
        replacement = frappe.get_doc("File", self.folder)
        replacement.set("custom_dinext_is_dms", 1)
        replacement.save()
        frappe.db.set_value("File", self.folder, "creation", "2025-01-01 00:00:00", update_modified=False)
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            chat.get_session(session)

    def test_text_retrieval_within_a_folder_excludes_matching_documents_outside_it(self):
        matching = []
        for folder in (self.child, ""):
            revision = make_revision(field_values={"folder": folder}, content=b"Unique synthetic cobalt ledger")
            frappe.db.set_value(
                c.VERSION, version_filters(revision.document, name=revision.source_version_id),
                "ocr_content", "Unique synthetic cobalt ledger",
            )
            register(revision)
            matching.append(revision.name)
        frappe.set_user(READER)
        filters = semantic.parse_filters(self.filters)
        chunks = semantic.retrieve_text("where is the cobalt ledger", filters, ChatConfig(chat_model="synthetic"))
        self.assertEqual({chunk["revision"] for chunk in chunks}, {matching[0]})

    def test_direct_search_checks_the_current_folder_after_ranking(self):
        revision = make_revision(field_values={"folder": self.child})
        register(revision)
        frappe.set_user(READER)
        source = semantic.binding(revision.document, revision.name, effective=True)
        chunk = {**source, "page": 1, "content": "Private search excerpt", "score": 1.0}

        def ranked_then_moved(*args, **kwargs):
            frappe.db.set_value(c.REVISION, revision.name, "folder", None)
            return [chunk]

        with patch.object(semantic, "configured", return_value=True), patch.object(semantic, "retrieve", side_effect=ranked_then_moved):
            result = semantic.search("search excerpt", self.filters)
        self.assertEqual(result["results"], [])
        self.assertTrue(semantic.readable(source))
