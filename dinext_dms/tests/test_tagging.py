import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate

from dinext_dms import constants as c, rag_config, revision_tags, tagging
from dinext_dms.console import edit_document, get_revision_fields, update_tags
from dinext_dms.ingestion import ingest
from dinext_dms.patches.migrate_revision_tags import execute as migrate_revision_tags
from dinext_dms.revisions import submit_revision
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, COMPANY, RESTRICTED, seed
from dinext_dms.trash import move_to_trash, restore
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

    def draft(self, text, *, document=None, ready=True, field_values=None):
        record = ingest(
            title="DMS-LOCAL-DEMO tags " + self.run_id,
            filename="tagging.txt",
            content=text.encode(),
            operation_id=frappe.generate_hash(length=24),
            company=None if document else COMPANY,
            category=None if document else ARCHIVE_CATEGORY,
            document=document,
            field_values=field_values,
        )
        if ready:
            self.ocr(record, text)
        return record

    def ocr(self, record, text):
        frappe.db.set_value(c.VERSION, version_filters(record.document, name=record.source_version_id),
                            {"ocr_status": "Completed", "ocr_content": text})
        tagging.enqueue_revision_tags(record.document, version=record.source_version_id)

    def submit(self, record):
        return submit_revision(record.name, frappe.generate_hash(length=24))

    def tag(self, name, algorithm, pattern="", *, active=True):
        return frappe.get_doc({
            "doctype": "Document Tag", "tag_name": f"{name} {self.run_id}",
            "matching_algorithm": algorithm, "match_pattern": pattern, "is_active": active,
        }).insert().name

    def assigned(self, revision):
        return set(revision_tags.assignments((revision.name,))[revision.name])

    def classify(self, messages, config, *, schema, max_tokens, before_send):
        before_send()
        request = json.loads(messages[1]["content"])
        return {key: name == getattr(self, "invoices", None) and "payment" in request["document"].lower()
                for key, name in request["tags"].items()}

    def test_matching_algorithms_preserve_manual_tags_and_skip_inactive_and_blank_rules(self):
        text = f"Sample {self.run_id} payment. Invoice ref {self.run_id}/2345."
        record = self.draft(text)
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
        update_tags(record.document, add=[manual], revision=record.name)
        self.assertTrue(tagging.tag_revision(record.name))
        test_tags = {manual, any_word, all_words, exact, regex, self.invoices, other_topic, never, blank, inactive, miss}
        selected = {manual, any_word, all_words, exact, regex, self.invoices}
        self.assertEqual(self.assigned(record) & test_tags, selected)
        self.assertEqual(
            frappe.db.count(c.REVISION_TAG, {"revision": record.name, "tag": ("in", list(selected))}),
            len(selected),
        )
        self.assertFalse(tagging.tag_revision(record.name))
        self.assertEqual(self.complete.call_count, 1)

    def test_draft_and_superseded_revision_receive_independent_tags(self):
        self.invoices = self.tag("Invoice", "Auto (Machine Learning)")
        first = self.submit(self.draft("Published payment " + self.run_id))
        draft = self.draft("Private draft payment " + self.run_id, document=first.document)
        private_tag = self.tag("Private OCR", "Exact match", "Private draft payment " + self.run_id)
        self.assertTrue(tagging.tag_revision(draft.name))
        self.assertIn(private_tag, self.assigned(draft))
        self.assertNotIn(private_tag, self.assigned(first))

        def publish_successor(*args, **kwargs):
            kwargs["before_send"]()
            self.submit(draft)
            return {key: True for key in kwargs["schema"]["schema"]["required"]}

        self.complete.side_effect = publish_successor
        self.assertTrue(tagging.tag_revision(first.name))
        self.assertIn(self.invoices, self.assigned(first))
        self.assertNotIn(private_tag, self.assigned(first))
        self.assertIn(private_tag, self.assigned(draft))

    def test_waits_for_text_and_removes_matches_when_completed_text_is_blank(self):
        record = self.draft("Waiting for OCR " + self.run_id, ready=False)
        self.invoices = self.tag("Invoice", "Auto (Machine Learning)")
        textual = self.tag("Reference", "Exact match", self.run_id)
        self.assertFalse(tagging.tag_revision(record.name))
        self.complete.assert_not_called()
        self.ocr(record, "Payment " + self.run_id)
        self.assertTrue(tagging.tag_revision(record.name))
        self.assertTrue({self.invoices, textual} <= self.assigned(record))
        self.ocr(record, " \n ")
        self.assertTrue(tagging.tag_revision(record.name))
        self.assertFalse({self.invoices, textual}.intersection(self.assigned(record)))
        self.assertEqual(self.complete.call_count, 1)

    def test_scheduled_revision_and_manual_ocr_correction(self):
        scheduled = self.submit(self.draft(
            "Scheduled " + self.run_id, field_values={c.EFFECTIVE_DATE: str(add_days(getdate(), 2))},
        ))
        tag = self.tag("Correction", "Exact match", self.run_id)
        self.assertEqual(scheduled.reload().publication_status, c.AWAITING_EFFECTIVE_DATE)
        self.assertTrue(tagging.tag_revision(scheduled.name))
        self.assertIn(tag, self.assigned(scheduled))

        effective = self.submit(self.draft("Effective initial " + self.run_id))
        tagging.tag_revision(effective.name)
        self.assertIn(tag, self.assigned(effective))
        payload = get_revision_fields(effective.document, effective.name)
        edit_document(effective.document, effective.name, {"ocr_content": "Corrected text"}, expected=payload["stamp"])
        self.assertTrue(tagging.tag_revision(effective.name))
        self.assertNotIn(tag, self.assigned(effective))

    def test_rule_update_deactivation_and_manual_suppression(self):
        record = self.draft("Operations " + self.run_id)
        tag = self.tag("Operations", "Exact match", self.run_id)
        self.assertTrue(tagging.tag_revision(record.name))
        self.assertIn(tag, self.assigned(record))
        update_tags(record.document, remove=[tag], revision=record.name)
        self.ocr(record, "Operations " + self.run_id)
        tagging.tag_revision(record.name)
        self.assertNotIn(tag, self.assigned(record))
        rule = frappe.get_doc("Document Tag", tag)
        rule.match_pattern = "Operations " + self.run_id
        rule.save()
        self.assertTrue(tagging.tag_revision(record.name))
        self.assertIn(tag, self.assigned(record))
        update_tags(record.document, add=[tag], revision=record.name)
        rule.is_active = 0
        rule.save()
        tagging.tag_revision(record.name)
        self.assertIn(tag, self.assigned(record))
        row = frappe.db.get_value(c.REVISION_TAG, {"revision": record.name, "tag": tag}, ["manual_tag", "automatic_tag"])
        self.assertEqual(row, (1, 0))

    def test_rule_changes_schedule_the_scan_after_commit(self):
        with patch.object(frappe.db.after_commit, "add") as deferred, patch.object(tagging, "_queue_scan") as scan:
            tag = self.tag("New rule", "Exact match", self.run_id)
            self.assertIn(scan, [call.args[0] for call in deferred.call_args_list])
            scan.assert_not_called()

            deferred.reset_mock()
            rule = frappe.get_doc("Document Tag", tag)
            rule.color = "#3856a0"
            rule.save()
            self.assertNotIn(scan, [call.args[0] for call in deferred.call_args_list])

            rule.match_pattern = "New pattern " + self.run_id
            rule.save()
            self.assertIn(scan, [call.args[0] for call in deferred.call_args_list])
            scan.assert_not_called()

    def test_manual_tags_migrate_to_all_revisions_and_are_inherited_once(self):
        from document_management.frappe_document_management.utils.document_provider import provider_write

        first = self.submit(self.draft("First " + self.run_id))
        second = self.draft("Second " + self.run_id, document=first.document)
        tag = self.tag("Legacy", "None")
        parent = frappe.get_doc(c.DOCUMENT, first.document)
        parent.append(c.TAGS_FIELD, {"tag": tag})
        with provider_write(c.PROVIDER):
            parent.save(ignore_permissions=True)
        migrate_revision_tags()
        migrate_revision_tags()
        self.assertIn(tag, self.assigned(first))
        self.assertIn(tag, self.assigned(second))
        self.assertEqual(frappe.db.count(c.REVISION_TAG, {"tag": tag}), 2)
        self.assertFalse(frappe.get_doc(c.DOCUMENT, first.document).tags)
        self.submit(second)
        third = self.draft("Third " + self.run_id, document=first.document)
        self.assertIn(tag, self.assigned(third))
        update_tags(first.document, remove=[tag], revision=third.name)
        self.assertNotIn(tag, self.assigned(third))
        self.assertIn(tag, self.assigned(second))

    def test_changed_ocr_or_rule_discards_a_model_response(self):
        self.invoices = self.tag("Invoice", "Auto (Machine Learning)")
        record = self.draft("Payment " + self.run_id)

        def outdated_text(*args, **kwargs):
            decisions = self.classify(*args, **kwargs)
            self.ocr(record, "Revised " + self.run_id)
            return decisions

        self.complete.side_effect = outdated_text
        self.assertFalse(tagging.tag_revision(record.name))
        self.assertNotIn(self.invoices, self.assigned(record))
        self.ocr(record, "Payment " + self.run_id)

        def outdated_rule(*args, **kwargs):
            decisions = self.classify(*args, **kwargs)
            frappe.db.set_value("Document Tag", self.invoices, "is_active", 0)
            return decisions

        self.complete.side_effect = outdated_rule
        self.assertFalse(tagging.tag_revision(record.name))
        self.assertNotIn(self.invoices, self.assigned(record))

    def test_invalid_classification_does_not_block_text_matching(self):
        self.invoices = self.tag("Invoice", "Auto (Machine Learning)")
        textual = self.tag("Reference", "Exact match", self.run_id)
        record = self.submit(self.draft("Synthetic reference " + self.run_id))
        self.complete.side_effect = None
        self.complete.return_value = {"unrecognized": True}
        self.assertTrue(tagging.tag_revision(record.name))
        self.assertIn(textual, self.assigned(record))
        self.assertNotIn(self.invoices, self.assigned(record))

    def test_model_recovery_preserves_confirmed_text_matches(self):
        self.invoices = self.tag("Invoice", "Auto (Machine Learning)")
        textual = self.tag("Reference", "Exact match", self.run_id)
        record = self.draft("Payment " + self.run_id)
        self.complete.side_effect = RuntimeError("Unavailable")
        self.assertTrue(tagging.tag_revision(record.name))
        self.assertIn(textual, self.assigned(record))
        self.assertNotIn(self.invoices, self.assigned(record))
        with self.assertRaises(frappe.RetryBackgroundJobError):
            tagging.tag_revision(record.name, retry_model=True)
        self.complete.side_effect = self.classify
        self.assertTrue(tagging.tag_revision(record.name, retry_model=True))
        self.assertTrue({textual, self.invoices} <= self.assigned(record))

    def test_scan_resumes_missing_work_and_defers_trashed_documents(self):
        first = self.draft("First " + self.run_id)
        other = self.draft("Other " + self.run_id)
        self.tag("Reference", "Exact match", self.run_id)
        move_to_trash(other.document)
        with (patch.object(tagging, "_SCAN_SIZE", 10000),
              patch.object(rag_config, "chat_configured", return_value=False),
              patch.object(tagging, "_queue_revision") as queue):
            tagging.scan_pending()
            scheduled = {call.args[0] for call in queue.call_args_list}
            self.assertIn(first.name, scheduled)
            self.assertNotIn(other.name, scheduled)
            tagging.tag_revision(first.name)
            restore(other.document)
            queue.reset_mock()
            tagging.scan_pending()
            scheduled = {call.args[0] for call in queue.call_args_list}
            self.assertNotIn(first.name, scheduled)
            self.assertIn(other.name, scheduled)

    def test_inaccessible_document_does_not_send_ocr_to_model(self):
        self.invoices = self.tag("Invoice", "Auto (Machine Learning)")
        record = self.submit(self.draft("Synthetic payment " + self.run_id))
        frappe.get_doc(c.DOCUMENT, record.document).db_set("only_me", 1)
        self.assertFalse(tagging.tag_revision(record.name, actor=RESTRICTED))
        frappe.set_user(RESTRICTED)
        self.assertFalse(tagging.tag_revision(record.name))
        self.complete.assert_not_called()
