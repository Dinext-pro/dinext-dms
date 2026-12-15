"""Use generated texts and fixed vectors to exercise Desk continuation."""

from unittest.mock import patch

import frappe
import numpy as np
from frappe.tests.utils import FrappeTestCase
from frappe.utils.password import decrypt

from dinext_dms import catalog, console, console_settings, semantic, semantic_catalog, trash
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.rag_config import EmbeddingConfig
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed

QUERY = "Delayed synthetic material deliveries"
CONFIG = EmbeddingConfig(document_model="fixed", query_model="fixed", min_semantic_score=0.5)


class TestConsolePagination(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")

    def settings(self, size):
        values = frappe.get_doc(c.SETTINGS)
        values.set(console_settings.PAGE_SIZE_FIELD, size)
        get_cached_doc = frappe.get_cached_doc
        self.enterContext(patch.object(
            frappe, "get_cached_doc",
            side_effect=lambda doctype, *args, **kwargs: (
                values if doctype == c.SETTINGS else get_cached_doc(doctype, *args, **kwargs)
            ),
        ))
        return values

    def embedding(self):
        self.enterContext(patch.object(semantic, "configured", return_value=True))
        self.enterContext(patch.object(semantic, "get_config", return_value=CONFIG))
        return self.enterContext(patch.object(
            semantic, "embed", return_value=np.asarray([[1, 0]], dtype="float32")
        ))

    def remember(self, page):
        if cursor := page.get("next_cursor"):
            snapshot = decrypt(cursor).split(":")[0]
            self.addCleanup(frappe.cache.delete_value, semantic_catalog._cache_key(snapshot))
        return page

    def test_configuration_initializes_missing_settings_and_preserves_a_custom_size(self):
        field = console_settings.PAGE_SIZE_FIELD
        savepoint = "dms_console_page_size"
        frappe.db.savepoint(savepoint)
        try:
            frappe.db.delete("Singles", {"doctype": c.SETTINGS, "field": field})
            console_settings.configure_default()
            settings = frappe.get_doc(c.SETTINGS)
            self.assertEqual(settings.get(field), console_settings.DEFAULT_PAGE_SIZE)
            settings.save()

            settings.set(field, 10)
            settings.save()
            console_settings.configure_default()
            self.assertEqual(frappe.get_doc(c.SETTINGS).get(field), 10)
        finally:
            frappe.db.rollback(save_point=savepoint)
            frappe.clear_document_cache(c.SETTINGS, c.SETTINGS)

    def test_size_defaults_validates_and_survives_empty_pages(self):
        values = self.settings(None)
        self.assertEqual(console_settings.page_size(), 25)
        for size in (25, 10, 1, 100):
            with self.subTest(size=size):
                values.set(console_settings.PAGE_SIZE_FIELD, size)
                console_settings.validate_settings(values)
                self.assertEqual(console.list_documents({"query": "id:does-not-exist"})["page_size"], size)
                self.assertEqual(trash.list_trashed(query="no-" + frappe.generate_hash())["page_size"], size)
        for size in (0, -5, 101):
            with self.subTest(size=size):
                values.set(console_settings.PAGE_SIZE_FIELD, size)
                with self.assertRaises(frappe.ValidationError):
                    console_settings.validate_settings(values)
                self.assertEqual(console_settings.page_size(), 25)

    def test_semantic_cursor_pages_all_matching_documents_in_stable_order(self):
        self.settings(25)
        embed = self.embedding()
        records = {}

        def chunks(*args):
            for index in reversed(range(109)):
                document = f"DOC-SYNTHETIC-{index:03}"
                revision = f"DMSREV-SYNTHETIC-{index:03}"
                text = f"Delivery report {index}. The carrier delivered the cement after the deadline."
                match = {"document": document, "revision": revision, "sha": str(index), "text_snapshot": str(index)}
                records[document] = (
                    frappe._dict(name=document, category=ARCHIVE_CATEGORY),
                    frappe._dict(name=revision, document=document, title=text),
                )
                similarity = 0.0 if index >= 107 else 1.0 if index == 106 else 0.75
                yield match, 1, text, np.asarray([similarity, 0], dtype="float32")
                yield match, 2, text, np.asarray([similarity / 2, 0], dtype="float32")

        self.enterContext(patch.object(semantic, "_rows", side_effect=chunks))
        self.enterContext(patch.object(semantic, "current_match", side_effect=lambda item, _: records[item["document"]]))
        self.enterContext(patch.object(catalog, "add_page_actions"))
        self.enterContext(patch.object(console, "_add_file_metadata"))
        filters = {"query": QUERY}
        page = self.remember(console.semantic_documents(filters))
        sizes, documents = [], []
        while True:
            sizes.append(len(page["items"]))
            documents.extend(row["document"] for row in page["items"])
            self.assertEqual(page["page_size"], 25)
            if page["next"] is None:
                break
            page = console.semantic_documents(filters, start=page["next"], cursor=page["next_cursor"])
        self.assertEqual(sizes, [25, 25, 25, 25, 7])
        self.assertEqual(documents, ["DOC-SYNTHETIC-106", *(f"DOC-SYNTHETIC-{n:03}" for n in range(106))])
        embed.assert_called_once()

    def test_continuation_rechecks_access_and_restarts_after_expiry_or_setting_change(self):
        seed(with_workflow=False)
        values = self.settings(1)
        embed = self.embedding()
        frappe.set_user(AUTHOR)
        revisions = []
        for index in range(3):
            text = f"{QUERY}. Truck {index} missed its scheduled slot."
            revision = ingest(
                title=text, filename="delivery.txt", content=text.encode(), management_mode=c.ARCHIVE,
                company=COMPANY, category=ARCHIVE_CATEGORY, operation_id=frappe.generate_hash(length=24),
            )
            register_archive(revision.name, frappe.generate_hash(length=24))
            revisions.append(revision)
        documents = sorted(row.document for row in revisions)
        frappe.set_user(READER)
        sources = [
            semantic.binding(row.document, row.name, effective=True)
            for row in revisions
        ]

        def chunks(*args):
            for source in sources:
                yield source, 1, QUERY, np.ones(2, dtype="float32")

        self.enterContext(patch.object(semantic, "_rows", side_effect=chunks))
        filters = {"query": QUERY}
        first = self.remember(console.semantic_documents(filters))
        self.assertEqual([item["document"] for item in first["items"]], documents[:1])
        cursor = first["next_cursor"]
        # The second document now belongs only to the author, while the search still belongs to the reader.
        frappe.db.set_value(c.DOCUMENT, documents[1], "only_me", 1)
        after = console.semantic_documents(filters, start=first["next"], cursor=cursor)
        self.assertEqual([item["document"] for item in after["items"]], documents[2:])
        self.assertIsNone(after["next"])
        embed.assert_called_once()

        snapshot = decrypt(cursor).split(":")[0]
        frappe.cache.delete_value(semantic_catalog._cache_key(snapshot))
        fresh = self.remember(console.semantic_documents(filters, start=first["next"], cursor=cursor))
        self.assertTrue(fresh["reset_paging"])
        self.assertEqual([item["document"] for item in fresh["items"]], documents[:1])
        self.assertEqual(embed.call_count, 2)

        values.set(console_settings.PAGE_SIZE_FIELD, 10)
        resized = console.semantic_documents(filters, start=fresh["next"], cursor=fresh["next_cursor"])
        self.assertTrue(resized["reset_paging"])
        self.assertEqual(resized["page_size"], 10)
        self.assertEqual([item["document"] for item in resized["items"]], documents[::2])
        self.assertIsNone(resized["next"])
