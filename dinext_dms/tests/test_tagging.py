import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import constants as c, rag_config, tagging
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import submit_revision
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, COMPANY, RESTRICTED, seed
from dinext_dms.versions import version_filters


class TestAutomaticTags(FrappeTestCase):
    def setUp(self):
        super().setUp()
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        self.run_id = frappe.generate_hash(length=12)
        self.enterContext(patch.object(frappe, "enqueue"))
        self.enterContext(patch.object(rag_config, "chat_configured", return_value=True))
        self.enterContext(patch.object(rag_config, "get_chat_config", return_value=rag_config.ChatConfig(
            chat_model="synthetic-chat",
        )))
        self.complete = self.enterContext(patch.object(rag_config, "complete_json", side_effect=self.classify))

    def draft(self, text, *, document=None):
        record = ingest(
            title="DMS-LOCAL-DEMO tags " + self.run_id,
            filename="tagging.txt",
            content=text.encode(),
            operation_id=frappe.generate_hash(length=24),
            company=None if document else COMPANY,
            category=None if document else ARCHIVE_CATEGORY,
            document=document,
        )
        frappe.db.set_value(c.VERSION, version_filters(record.document, name=record.source_version_id),
                            {"ocr_status": "Completed", "ocr_content": text})
        return record

    def submit(self, record):
        return submit_revision(record.name, frappe.generate_hash(length=24))

    def tag(self, name, algorithm, pattern="", *, active=True):
        return frappe.get_doc({
            "doctype": "Document Tag", "tag_name": f"{name} {self.run_id}",
            "matching_algorithm": algorithm, "match_pattern": pattern, "is_active": active,
        }).insert().name

    def assigned(self, document):
        return {row.tag for row in frappe.get_doc(c.DOCUMENT, document).get(c.TAGS_FIELD)}

    def classify(self, messages, config, *, schema, max_tokens, before_send):
        before_send()
        request = json.loads(messages[1]["content"])
        return {key: name == self.invoices and "payment" in request["document"].lower()
                for key, name in request["tags"].items()}

    def test_matching_algorithms_preserve_manual_tags_and_skip_inactive_and_blank_rules(self):
        text = f"Sample {self.run_id} payment. Invoice ref {self.run_id}/2345."
        record = self.submit(self.draft(text))
        manual = self.tag("Manual only", "None", self.run_id)
        any_word = self.tag("Either term", "Any word", f"absent{self.run_id} {self.run_id}")
        all_words = self.tag("Both terms", "All words", f"PAYMENT {self.run_id}")
        exact = self.tag("Full phrase", "Exact match", f"sample {self.run_id} PAYMENT")
        regex = self.tag("Reference pattern", "Regular expression", rf"{self.run_id}/\d{{4}}")
        self.invoices = self.tag("Invoices", "Auto (Machine Learning)")
        other_topic = self.tag("Minutes", "Auto (Machine Learning)")
        never = self.tag("Unassigned manual", "None", self.run_id)
        blank = self.tag("Blank rule", "All words", " \t ")
        inactive = self.tag("Disabled rule", "Any word", self.run_id, active=False)
        miss = self.tag("Absent word", "All words", f"{self.run_id} missingword")
        from dinext_dms.console import update_tags

        update_tags(record.document, add=[manual])
        self.assertTrue(tagging.tag_effective_revision(record.document, revision=record.name))
        test_tags = {manual, any_word, all_words, exact, regex, self.invoices, other_topic, never, blank, inactive, miss}
        selected = {manual, any_word, all_words, exact, regex, self.invoices}
        self.assertEqual(self.assigned(record.document) & test_tags, selected)
        self.assertEqual(
            frappe.db.count("Document Tag Link", {
                "parent": record.document, "parenttype": "Document", "parentfield": "tags",
                "tag": ("in", list(selected)),
            }),
            len(selected),
        )
        self.assertFalse(tagging.tag_effective_revision(record.document, version=record.source_version_id))

    def test_unpublished_and_superseded_sources_do_not_assign_tags(self):
        self.invoices = self.tag("Invoice", "Auto (Machine Learning)")
        first = self.submit(self.draft("Nonmatching published text " + self.run_id))
        draft = self.draft("Private draft payment " + self.run_id, document=first.document)
        private_tag = self.tag("Private OCR", "Exact match", "Private draft payment " + self.run_id)
        self.assertFalse(tagging.tag_effective_revision(first.document, version=draft.source_version_id))
        self.complete.assert_not_called()

        def publish_successor(*args, **kwargs):
            kwargs["before_send"]()
            self.submit(draft)
            return {key: True for key in kwargs["schema"]["schema"]["required"]}

        self.complete.side_effect = publish_successor
        self.assertFalse(tagging.tag_effective_revision(first.document, revision=first.name))
        self.assertNotIn(self.invoices, self.assigned(first.document))
        self.assertNotIn(private_tag, self.assigned(first.document))

    def test_invalid_classification_does_not_block_text_matching(self):
        self.invoices = self.tag("Invoice", "Auto (Machine Learning)")
        textual = self.tag("Reference", "Exact match", self.run_id)
        record = self.submit(self.draft("Synthetic reference " + self.run_id))
        self.complete.side_effect = None
        self.complete.return_value = {"unrecognized": True}
        self.assertTrue(tagging.tag_effective_revision(record.document, revision=record.name))
        self.assertIn(textual, self.assigned(record.document))
        self.assertNotIn(self.invoices, self.assigned(record.document))

    def test_inaccessible_document_does_not_send_ocr_to_model(self):
        self.invoices = self.tag("Invoice", "Auto (Machine Learning)")
        record = self.submit(self.draft("Synthetic payment " + self.run_id))
        frappe.get_doc(c.DOCUMENT, record.document).db_set("only_me", 1)
        frappe.set_user(RESTRICTED)
        self.assertFalse(tagging.tag_effective_revision(record.document, revision=record.name))
        self.complete.assert_not_called()
