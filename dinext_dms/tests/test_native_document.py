from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from document_management.frappe_document_management.page.document_management_console import (
    document_management_console as native,
)
from document_management.frappe_document_management.rag.service import get_allowed_documents
from document_management.frappe_document_management.utils.archive_lifecycle import permanently_delete_document
from document_management.frappe_document_management.utils.document_provider import provider_write, standalone_filters
from document_management.frappe_document_management.utils.ocr_worker import process_ocr

from dinext_dms import constants as c


class TestNativeDocumentOwnership(FrappeTestCase):
    def test_owned_row_is_excluded_from_standalone_operations(self):
        frappe.set_user("Administrator")
        autoname = frappe.generate_hash(length=10)
        values = {"doctype": c.DOCUMENT, "title": f"DMS provider isolation {autoname}"}
        with (
            patch("document_management.frappe_document_management.doctype.document.document.Document.enqueue_processing") as enqueue,
            patch("document_management.frappe_document_management.doctype.document.document.publish_document_change"),
        ):
            autonomous = frappe.get_doc(values).insert(ignore_permissions=True)
            native_calls = enqueue.call_count
            self.assertGreater(native_calls, 0)
            with provider_write(c.PROVIDER):
                managed = frappe.get_doc({**values, c.OWNER_FIELD: c.PROVIDER}).insert(ignore_permissions=True)
            self.assertEqual(enqueue.call_count, native_calls)

        names = [autonomous.name, managed.name]
        filters = standalone_filters({"name": ("in", names)})
        self.assertEqual(frappe.get_all(c.DOCUMENT, filters=filters, pluck="name"), [autonomous.name])
        self.assertEqual(get_allowed_documents({"documents": names}, "Administrator"), {autonomous.name})
        with self.assertRaises(frappe.DoesNotExistError):
            native.download_document_file(managed.name)
        with self.assertRaises(frappe.DoesNotExistError):
            native.restore_documents([managed.name])
        with self.assertRaises(frappe.DoesNotExistError):
            permanently_delete_document(managed.name)
        with patch.object(frappe.db, "set_value", wraps=frappe.db.set_value) as update:
            process_ocr(managed.name)
            update.assert_not_called()

        managed.set(c.OWNER_FIELD, None)
        with self.assertRaises(frappe.PermissionError):
            managed.save(ignore_permissions=True)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, managed.name, c.OWNER_FIELD), c.PROVIDER)
        with self.assertRaises(frappe.PermissionError):
            frappe.get_doc({
                "doctype": "DocShare", "share_doctype": c.DOCUMENT,
                "share_name": managed.name, "everyone": 1, "read": 1,
            }).insert(ignore_permissions=True)
