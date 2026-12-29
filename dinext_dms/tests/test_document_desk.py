import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import console, constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, RESTRICTED, seed


class TestDocumentDesk(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        frappe.set_user(AUTHOR)
        self.v1 = self.ingest("Effective")
        register_archive(self.v1.name, frappe.generate_hash(length=20))
        self.v2 = self.ingest("Working", self.v1.document)
        self.addCleanup(frappe.set_user, "Administrator")

    def ingest(self, label, document=None):
        key = frappe.generate_hash(length=20)
        return ingest(title=f"{label} {key}", document_number=key, document=document,
                      filename="desk.txt", content=key.encode(), operation_id=key,
                      category=ARCHIVE_CATEGORY, company=COMPANY, management_mode=c.ARCHIVE)

    def test_same_card_without_disclosing_hidden_revision_or_storage(self):
        from dinext_dms.document_desk import form_document, list_rows

        for actor, allowed in [(AUTHOR, [self.v2.name, self.v1.name]), (READER, [self.v1.name])]:
            frappe.set_user(actor)
            record, info = form_document(self.v1.document)
            detail = record["__onload"]["dinext_document"]
            self.assertEqual(detail, console.get_document(self.v1.document))
            self.assertEqual([r["name"] for r in detail["history"]], allowed)
            self.assertEqual(record["title"], self.v1.title)
            self.assertEqual(info.permissions["write"], 0)
            self.assertNotIn(c.WORKING, record)
            self.assertNotIn("versions", record)
            rows, total = list_rows(fields=["name", "title", "document_code", "current_version"],
                                    filters=[["Document", "name", "=", self.v1.document]])
            self.assertEqual(total, 1)
            self.assertEqual(rows[0].title, self.v1.title)
            self.assertEqual(rows[0].document_code, self.v1.document_number)
            if actor == READER:
                self.assertNotIn(self.v2.name, frappe.as_json(record))
                self.assertNotIn(self.v2.title, frappe.as_json(record))
                from dinext_dms.document_desk import get_docinfo

                for supplied in (frappe.get_doc(c.DOCUMENT, self.v1.document), frappe.as_json(record)):
                    get_docinfo(doc=supplied)
                    self.assertEqual(frappe.response.docinfo.permissions["write"], 0)
                    self.assertFalse(frappe.response.docinfo.versions)

    def test_revoked_access_and_draft_only_list_match_form(self):
        from dinext_dms.document_desk import form_document, list_rows

        draft = self.ingest("Private")
        for actor, record, expected in [(AUTHOR, draft, 1), (READER, draft, 0), (RESTRICTED, self.v1, 0)]:
            frappe.set_user(actor)
            _, count = list_rows(fields=["name"], filters=[["Document", "name", "=", record.document]])
            self.assertEqual(count, expected)
            if not expected:
                with self.assertRaises(frappe.DoesNotExistError):
                    form_document(record.document)
                frappe.clear_messages()

    def test_raw_save_refused_and_command_visible_from_both_surfaces(self):
        from dinext_dms.document_desk import form_document

        parent = frappe.get_doc(c.DOCUMENT, self.v1.document)
        parent.title = "Raw update"
        with self.assertRaises(frappe.PermissionError):
            parent.save()
        frappe.clear_messages()
        console.quick_edit(parent.name, self.v1.name, review_date="2031-06-01")
        self.assertEqual(str(form_document(parent.name)[0]["review_date"]), "2031-06-01")
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            console.quick_edit(parent.name, self.v1.name, review_date="2031-06-02")
        self.assertEqual(str(console.get_document(parent.name)["review_date"]), "2031-06-01")

    def test_standard_and_managed_records_share_filters_sort_order_and_count(self):
        from unittest.mock import patch

        from dinext_dms.document_desk import getdoc, list_rows

        frappe.set_user("Administrator")
        with patch("document_management.frappe_document_management.doctype.document.document.Document.enqueue_processing"):
            standalone = frappe.get_doc({"doctype": c.DOCUMENT, "title": "Autonomous form document"}).insert()
        filters = {"name": ["in", [standalone.name, self.v1.document]]}
        one, total = list_rows(["name", "title"], filters, "name asc", page_length=1)
        two, second_total = list_rows(["name", "title"], filters, "name asc", start=1, page_length=1)
        self.assertEqual(total, second_total)
        self.assertEqual(total, 2)
        self.assertEqual([one[0].name, two[0].name], sorted([standalone.name, self.v1.document]))
        self.assertEqual({one[0].title, two[0].title}, {self.v1.title, standalone.title})
        with patch("frappe.desk.form.load.getdoc", autospec=True) as native:
            # The stock form loader is still used for autonomous documents.
            native.__module__, native.__name__ = "frappe.desk.form.load", "getdoc"
            getdoc(c.DOCUMENT, standalone.name)
            native.assert_called_once_with(doctype=c.DOCUMENT, name=standalone.name)

    def test_loss_of_category_access_removes_managed_form_and_list_row(self):
        from dinext_dms.document_desk import form_document, list_rows

        frappe.set_user(READER)
        self.assertEqual(form_document(self.v1.document)[0].name, self.v1.document)
        frappe.set_user("Administrator")
        restricted = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": "DMS Desk restricted " + frappe.generate_hash(length=12),
            c.CATEGORY_MODE: c.ARCHIVE, "roles_with_access": [{"role": c.EDITOR}],
            "custom_dinext_full_roles": [{"role": c.EDITOR}],
        }).insert()
        frappe.db.set_value(c.DOCUMENT, self.v1.document, "category", restricted.name)
        frappe.set_user(READER)
        self.assertEqual(list_rows(["name"], {"name": self.v1.document}), ([], 0))
        with self.assertRaises(frappe.DoesNotExistError):
            form_document(self.v1.document)

    def test_new_unassigned_category_denies_a_reader_with_document_read(self):
        frappe.set_user("Administrator")
        category = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": "DMS Desk open " + frappe.generate_hash(length=12),
            c.CATEGORY_MODE: c.ARCHIVE,
        }).insert()
        frappe.db.set_value(c.DOCUMENT, self.v1.document, "category", category.name)
        frappe.set_user(READER)
        with self.assertRaises(frappe.DoesNotExistError):
            console.get_document(self.v1.document)

    def test_record_only_me_removes_reader_access_to_list_and_original(self):
        from dinext_dms.api import read_revision
        from dinext_dms.document_desk import list_rows

        frappe.db.set_value(c.DOCUMENT, self.v1.document, "only_me", 1)
        frappe.set_user(READER)
        self.assertEqual(list_rows(["name"], {"name": self.v1.document}), ([], 0))
        with self.assertRaises(frappe.DoesNotExistError):
            console.get_document(self.v1.document)
        with self.assertRaises(frappe.PermissionError):
            read_revision(self.v1.name)
        frappe.set_user(AUTHOR)
        self.assertEqual(console.get_document(self.v1.document)["name"], self.v1.document)

    def test_frappe_read_without_dms_role_does_not_grant_managed_access(self):
        from unittest.mock import patch

        from dinext_dms.api import read_revision
        from dinext_dms.document_desk import list_rows

        frappe.set_user(READER)
        self.assertTrue(frappe.has_permission(c.DOCUMENT, "read", ignore_share_permissions=True))
        with patch("dinext_dms.access.roles", return_value=set()):
            self.assertEqual(list_rows(["name"], {"name": self.v1.document}), ([], 0))
            with self.assertRaises(frappe.DoesNotExistError):
                console.get_document(self.v1.document)
            with self.assertRaises(frappe.PermissionError):
                read_revision(self.v1.name)

    def test_document_read_role_revocation_also_blocks_console_and_original(self):
        from unittest.mock import patch

        from frappe.permissions import get_role_permissions
        from dinext_dms.api import read_revision

        def restricted(meta, user=None, is_owner=None, debug=False):
            allowed = get_role_permissions(meta, user=user, is_owner=is_owner, debug=debug)
            if getattr(meta, "name", meta) == c.DOCUMENT and (user or frappe.session.user) == READER:
                return frappe._dict(allowed, read=0, select=0)
            return allowed

        frappe.set_user(READER)
        self.assertEqual(console.get_document(self.v1.document)["name"], self.v1.document)
        with patch("frappe.permissions.get_role_permissions", side_effect=restricted):
            with self.assertRaises(frappe.DoesNotExistError):
                console.get_document(self.v1.document)
            with self.assertRaises(frappe.PermissionError):
                read_revision(self.v1.name)

    def test_optional_kanban_diagnostic_only_removed_after_successful_document_metadata_load(self):
        from unittest.mock import patch

        from dinext_dms.document_desk import getdoctype

        warning = frappe._("User {0} does not have doctype access via role permission for document {1}").format(
            frappe.bold(frappe.session.user), frappe.bold(frappe._("Kanban Board"))
        )
        def native(**_kwargs):
            frappe.msgprint(warning)
            frappe.msgprint("Other metadata message")
            return "use_cache"

        frappe.clear_messages()
        frappe.msgprint(warning)
        with patch("dinext_dms.document_desk._fallback", return_value=native):
            self.assertEqual(getdoctype(c.DOCUMENT), "use_cache")
            self.assertEqual([entry.message for entry in frappe.local.message_log], [warning, "Other metadata message"])
            frappe.clear_messages()
            getdoctype("Task")
            self.assertEqual(frappe.local.message_log[0].message, warning)

        def denied(**_kwargs):
            frappe.throw(warning, frappe.PermissionError)

        frappe.clear_messages()
        with patch("dinext_dms.document_desk._fallback", return_value=denied):
            with self.assertRaises(frappe.PermissionError):
                getdoctype(c.DOCUMENT)
        self.assertEqual(frappe.local.message_log[0].message, warning)
        frappe.clear_messages()
