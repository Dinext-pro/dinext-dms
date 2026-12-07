import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

import frappe
from frappe.client import get
from frappe.tests.utils import FrappeTestCase
from frappe.utils.file_manager import save_file
from werkzeug.wrappers import Response

from dinext_common.workflow_approval import notifications
from dinext_common.workflow_approval.api import apply_workflow, vote
from dinext_dms import api, approvals, attachments, catalog, console, document_desk, portability, sharing
from dinext_dms import constants as c
from dinext_dms.access import check_target, document_allowed
from dinext_dms.ingestion import ingest, resolve_destination
from dinext_dms.tests.fixtures import (
    ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed, seed_attachment_project, seed_primary_access_category,
    set_workflow_request,
)


class TestPrimaryContextAccess(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed()
        frappe.db.savepoint("primary_context_access")
        self.addCleanup(self._restore)
        self._set_independent_access(False)
        packages = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(portability, "_package_root", return_value=Path(packages)))
        self.project = seed_attachment_project("DMS-LOCAL-DEMO Primary Access " + self.token())
        self.assertIsNone(check_target("Project", self.project, user=READER))

    @staticmethod
    def token():
        return frappe.generate_hash(length=24)

    def _restore(self):
        frappe.set_user("Administrator")
        frappe.db.rollback(save_point="primary_context_access")
        frappe.clear_document_cache(c.SETTINGS, c.SETTINGS)
        frappe.clear_cache(user=READER)
        frappe.clear_cache(user=AUTHOR)

    def _set_independent_access(self, enabled):
        frappe.db.set_single_value(c.SETTINGS, "custom_dinext_allow_without_primary_read", int(enabled))
        frappe.clear_document_cache(c.SETTINGS, c.SETTINGS)

    def _revision(self, *, doctype="Project", target=None, category=ARCHIVE_CATEGORY, document=None, submit=True):
        frappe.set_user(AUTHOR)
        context = {} if document else {
            "primary_doctype": doctype, "primary_name": target or self.project, "category": category, "company": COMPANY,
        }
        with patch("frappe.enqueue"):
            revision = ingest(
                title="Synthetic independent DMS access", document=document,
                operation_id=self.token(), filename="primary-access.txt", content=b"Document outside the project ACL",
                **context,
            )
            if submit:
                api.submit_revision(revision.name, self.token())
        # Load a fresh document so permission checks use the acting user's rights.
        return frappe.get_doc(c.REVISION, revision.name)

    def test_setting_and_internal_card_use_live_primary_read_access(self):
        field = frappe.get_meta(c.SETTINGS).get_field("custom_dinext_allow_without_primary_read")
        self.assertIsNotNone(field)
        self.assertEqual((field.fieldtype, int(field.default)), ("Check", 0))
        effective = self._revision()
        working = self._revision(document=effective.document, submit=False)

        frappe.set_user(READER)
        with self.assertRaises((frappe.PermissionError, frappe.DoesNotExistError)):
            console.get_document(effective.document)
        self.assertFalse(console.list_documents({"query": effective.document})["items"])

        self._set_independent_access(True)
        card = console.get_document(effective.document)
        self.assertEqual(card["effective"]["name"], effective.name)
        self.assertIsNone(card["working"])
        self.assertIsNone(card["primary_context"])
        self.assertNotIn(self.project, json.dumps(card, default=str))
        detail, _ = document_desk.form_document(effective.document)
        self.assertFalse(detail.get("party_name"))
        self.assertFalse(get(c.REVISION, effective.name).get("primary_name"))
        raw = json.dumps({"docs": [effective.as_dict()], "message": {"comment": "OK"}}, default=str)
        response = Response(raw, mimetype="application/json")
        document_desk.redact_native_revision_response(None, response)
        body = response.get_json()
        self.assertEqual(body["docs"][0]["name"], effective.name)
        self.assertEqual(body["message"], {"comment": "OK"})
        self.assertNotIn(self.project, response.get_data(as_text=True))
        response = Response(raw, mimetype="application/json")
        with patch.object(document_desk, "revision_primary_is_visible", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                document_desk.redact_native_revision_response(None, response)
        self.assertNotIn(self.project, response.get_data(as_text=True))
        with self.assertRaises(frappe.PermissionError):
            effective.before_print(None)
        self.assertFalse(approvals.workflow_email_permission(None, effective, READER))
        for guessed_project in (self.project, "Other-Project"):
            with self.assertRaises(frappe.DoesNotExistError):
                document_desk.client_get(c.REVISION, filters={"name": effective.name, "primary_name": guessed_project})
        payload = console.get_revision_fields(effective.document, effective.name)
        self.assertNotIn(self.project, json.dumps(payload, default=str))
        self.assertEqual(api.read_revision(effective.name).get_data(), b"Document outside the project ACL")
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(working.name)
        with self.assertRaises(frappe.PermissionError):
            catalog.matching_references("Project", self.project)

        frappe.set_user(AUTHOR)
        self.assertEqual(console.get_document(effective.document)["primary_context"]["name"], self.project)
        self.assertEqual(get(c.REVISION, effective.name).get("primary_name"), self.project)

    def test_editing_the_document_preserves_the_hidden_link(self):
        revision = self._revision()
        frappe.set_user("Administrator")
        secondary = seed_attachment_project("DMS-LOCAL-DEMO Secondary Access " + self.token(), editor=READER)
        reference = catalog.link(revision.document, "Project", secondary)
        self._set_independent_access(True)
        frappe.get_doc("User", READER).add_roles(c.EDITOR)
        self.assertIsNone(check_target("Project", self.project, user=READER))

        frappe.set_user(READER)
        fields = console.get_revision_fields(revision.document, revision.name)
        self.assertIn("review_date", fields["editable"])
        self.assertFalse(revision.has_permission("write"))
        card = console.get_document(revision.document)
        self.assertFalse(card["can_edit_references"])
        self.assertFalse(next(item["can_remove"] for item in card["references"] if item["id"] == reference))
        for guessed_project in (self.project, "Other-Project"):
            with self.assertRaises(frappe.PermissionError):
                resolve_destination(
                    title=None, document=revision.document, company=None, category=None,
                    primary_doctype="Project", primary_name=guessed_project,
                )
        console.edit_document(
            revision.document, revision.name, {"review_date": "2042-08-04"},
            expected=fields["stamp"], operation_id=self.token(),
        )
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, revision.document, c.TARGET_NAME), self.project)
        with self.assertRaises(frappe.PermissionError):
            catalog.link(revision.document, "Project", secondary)
        with self.assertRaises(frappe.PermissionError):
            catalog.unlink(revision.document, reference)

    def test_direct_submit_still_works_through_the_dms_card(self):
        effective = self._revision()
        working = self._revision(document=effective.document, submit=False)
        self._set_independent_access(True)
        frappe.set_user("Administrator")
        frappe.share.remove("Project", self.project, AUTHOR)
        self.assertIsNone(check_target("Project", self.project, user=AUTHOR))

        frappe.set_user(AUTHOR)
        self.assertTrue(console.get_document(working.document)["working"]["can_submit"])
        self.assertFalse(working.has_permission("submit"))
        api.submit_revision(working.name, self.token())
        self.assertEqual(console.get_document(working.document)["effective"]["name"], working.name)

    def test_legacy_or_ambiguous_primary_link_still_requires_read(self):
        revision = self._revision()
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        self._set_independent_access(True)
        with patch("dinext_dms.access.target_company_mapping", return_value=(COMPANY, True)):
            self.assertFalse(document_allowed(parent, READER))
            self.assertTrue(document_allowed(parent, AUTHOR))
        parent.set(c.TARGET_CREATION, None)
        self.assertFalse(document_allowed(parent, READER))
        self.assertTrue(document_allowed(parent, AUTHOR))

    def test_category_and_company_still_limit_access(self):
        revision = self._revision()
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        self._set_independent_access(True)
        self.assertTrue(document_allowed(parent, READER))
        frappe.set_user("Administrator")
        frappe.db.set_value("Project", self.project, "company", "Different synthetic company")
        self.assertFalse(document_allowed(parent, READER))
        frappe.db.set_value("Project", self.project, "company", COMPANY)
        self.assertTrue(document_allowed(parent, READER))
        category = frappe.get_doc(c.CATEGORY, parent.category)
        category.only_me = 1
        category.save(ignore_permissions=True)
        self.addCleanup(frappe.clear_document_cache, c.CATEGORY, parent.category)
        self.assertFalse(document_allowed(parent, READER))

    def test_record_identity_still_limits_access(self):
        frappe.set_user("Administrator")
        note = frappe.get_doc(doctype="Note", title="Private primary source " + self.token(), public=0).insert()
        frappe.share.add("Note", note.name, AUTHOR, read=1, notify=0)
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value=set()):
            revision = self._revision(doctype="Note", target=note.name)
        self._set_independent_access(True)
        frappe.set_user(READER)
        self.assertIsNone(check_target("Note", note.name, user=READER))
        self.assertEqual(console.get_document(revision.document)["effective"]["name"], revision.name)

        frappe.set_user("Administrator")
        frappe.db.set_value("Note", note.name, "creation", "2000-01-01 00:00:00")
        frappe.set_user(READER)
        with self.assertRaises((frappe.PermissionError, frappe.DoesNotExistError)):
            console.get_document(revision.document)

    def test_custom_doctype_uses_the_same_access_rules(self):
        name = "DMS Primary Target " + frappe.generate_hash(length=9)
        frappe.get_doc({
            "doctype": "DocType", "name": name, "module": "Dinext DMS", "custom": 1, "issingle": 1,
            "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
            "permissions": [{"role": c.EDITOR, "read": 1, "write": 1}],
        }).insert()
        self.addCleanup(frappe.clear_cache, doctype=name)
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value={name}):
            revision = self._revision(doctype=name, target=name)
        frappe.set_user(READER)
        self.assertIsNone(check_target(name, name, user=READER))
        with self.assertRaises((frappe.PermissionError, frappe.DoesNotExistError)):
            console.get_document(revision.document)
        self._set_independent_access(True)
        self.assertIsNone(console.get_document(revision.document)["primary_context"])

    def test_private_source_attachment_still_requires_file_read(self):
        filename = "source-" + self.token() + ".txt"
        content = b"Synthetic private source attached to a project"
        file = save_file(filename, content, "Project", self.project, is_private=1)

        frappe.set_user(AUTHOR)
        candidate = next(row for row in attachments.candidates("Project", {"record": self.project})["items"]
                         if row["file"] == file.name)
        entry = {key: candidate[key] for key in ("file", "selection")}
        result = attachments._register_one("Project", entry, COMPANY, ARCHIVE_CATEGORY)
        revision = result["revision"]
        if not frappe.db.get_value(c.REVISION, revision, "docstatus"):
            api.submit_revision(revision, self.token())
        self._set_independent_access(True)

        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            api.read_revision(revision)

    def test_existing_guest_link_requires_the_publishers_primary_access(self):
        frappe.get_doc("User", AUTHOR).add_roles(sharing.PUBLISHER)
        frappe.db.set_value(c.CATEGORY, ARCHIVE_CATEGORY, sharing.CATEGORY_POLICY, 1)
        self.addCleanup(frappe.clear_document_cache, c.CATEGORY, ARCHIVE_CATEGORY)
        revision = self._revision()
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        with patch.dict(frappe.conf, {sharing.ENABLED_CONFIG: 1}):
            self.assertTrue(sharing.can_share(parent, revision))
            issued = sharing.create_share_link(parent.name, file_version=sharing.ORIGINAL)
            link = frappe.get_doc(sharing.DOCTYPE, issued["name"])
            frappe.set_user("Guest")
            self.assertTrue(sharing.resolve_guest_share(link, parent, True))
            self._set_independent_access(True)
            frappe.set_user("Administrator")
            frappe.share.remove("Project", self.project, AUTHOR)
            frappe.set_user(AUTHOR)
            self.assertIsNone(check_target("Project", self.project, user=AUTHOR))
            self.assertEqual(console.get_document(parent.name)["effective"]["name"], revision.name)
            self.assertFalse(sharing.can_share(parent, revision))
            with self.assertRaises(frappe.PermissionError):
                sharing.create_share_link(parent.name, file_version=sharing.ORIGINAL)
            frappe.set_user("Guest")
            with self.assertRaises(frappe.PermissionError):
                sharing.resolve_guest_share(link, parent, True)

    def test_acknowledgment_and_prepared_export_recheck_access(self):
        category = seed_primary_access_category()
        revision = self._revision(category=category)
        self._set_independent_access(True)
        set_workflow_request(revision, c.ACK_REQUESTED)

        started = apply_workflow({"doctype": c.REVISION, "name": revision.name}, c.ACK_START, request_id=self.token())
        self.assertTrue(started["transitioned"])
        source = revision.reload()
        task_name = frappe.db.get_value("Workflow Task", {
            "reference_doctype": source.doctype, "reference_name": source.name,
            "approver": READER, "status": "Working", "round_status": "Open",
        })
        self.assertTrue(task_name)
        task = frappe.get_doc("Workflow Task", task_name)
        self.assertIn(f"revision={revision.name}", approvals.acknowledgment_digest_item(task, source, READER)["link"])
        self.assertTrue(notifications.recipient_can_read(task, source, READER))

        frappe.set_user(READER)
        self.assertTrue(console.get_revision_actions(revision.document, revision.name))
        package = portability.export_package([{"document": revision.document, "revision": revision.name}])["package_id"]
        response = portability.download_package(package)
        with ZipFile(BytesIO(response.get_data())) as archive:
            self.assertNotIn(self.project, archive.read("manifest.json").decode())
        self._set_independent_access(False)
        self.assertFalse(approvals.acknowledgment_digest_item(task, source, READER))
        self.assertFalse(notifications.recipient_can_read(task, source, READER))
        with self.assertRaises(frappe.PermissionError):
            portability.download_package(package)
        with self.assertRaises(frappe.PermissionError):
            vote(task_name, action=c.ACK_CONFIRM, request_id=self.token())

        self._set_independent_access(True)
        self.assertTrue(vote(task_name, action=c.ACK_CONFIRM, request_id=self.token())["transitioned"])
        self.assertEqual(source.reload().get(c.ACK_STATE), c.ACK_COMPLETED)
