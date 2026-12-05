from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import constants as c, document_fields as fields
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, seed


@contextmanager
def custom_metadata(doctype, definitions):
    """Use Frappe Meta with Custom Field definitions without changing the site's schema."""
    original = frappe.get_meta
    meta = original(doctype, cached=False)
    for definition in definitions:
        if df := meta.get_field(definition["fieldname"]):
            df.update(definition)
        else:
            meta.append("fields", {"label": definition["fieldname"], "is_custom_field": 1, "permlevel": 0, **definition})
    meta.init_field_caches()
    meta.__dict__.pop("_valid_columns", None)

    def get_meta(dt, *args, **kwargs):
        return meta if dt == doctype else original(dt, *args, **kwargs)

    with patch.object(frappe, "get_meta", side_effect=get_meta), patch.dict(frappe.local.new_doc_templates, clear=True):
        yield meta


class TestDocumentFieldMetadata(FrappeTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        frappe.set_user("Administrator")
        seed(with_workflow=False)

    def setUp(self):
        frappe.set_user(AUTHOR)
        self.addCleanup(frappe.set_user, "Administrator")

    def parent(self):
        parent = frappe.new_doc(c.DOCUMENT)
        parent.update({"title": "DMS metadata test", "category": ARCHIVE_CATEGORY, c.COMPANY: COMPANY})
        return parent

    def prepare(self, parent, changes=None, **kwargs):
        return fields.prepare_ingest(parent, parent.title, "DMS-METADATA", changes, original_sha256="01" * 32,
                                     **kwargs)[1]

    def test_revision_number_preserves_the_native_code_of_each_new_document(self):
        cases = (
            ("DOC-ONE", None, "A-100", "A-100", None),
            ("DOC-TWO", "NATIVE-2", "A-100", "A-100", "NATIVE-2"),
            ("DOC-THREE", None, "DOC-ONE", "DOC-ONE", None),
            ("DOC-FOUR", None, "", "DOC-FOUR", "DOC-FOUR"),
        )
        for name, native_code, supplied, expected_number, expected_code in cases:
            with self.subTest(document=name):
                parent = self.parent()
                parent.name, parent.document_code = name, native_code
                number, snapshot = fields.prepare_ingest(parent, parent.title, supplied, {},
                                                         original_sha256="01" * 32)
                self.assertEqual(number, expected_number)
                self.assertEqual(parent.document_code, expected_code)
                self.assertNotIn("document_code", snapshot)

    def test_first_revision_records_values_set_by_standard_before_save(self):
        from dinext_dms.ingestion import ingest
        from dinext_dms.revisions import snapshot_fields

        title = "DMS metadata server default " + frappe.generate_hash(length=12)
        frappe.set_user("Administrator")
        script = frappe.get_doc({
            "doctype": "Server Script", "name": title, "script_type": "DocType Event",
            "reference_doctype": c.DOCUMENT, "doctype_event": "Before Save",
            "script": f"if doc.title == {title!r}:\n    doc.description = '<p>Server value</p>'",
        }).insert()
        self.addCleanup(frappe.delete_doc, "Server Script", script.name, ignore_permissions=True)
        frappe.set_user(AUTHOR)
        revision = ingest(filename="standard-validator.txt", content=b"Synthetic metadata validation",
                          operation_id=frappe.generate_hash(length=24), title=title,
                          category=ARCHIVE_CATEGORY, company=COMPANY)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, revision.document, "description"), "<p>Server value</p>")
        self.assertEqual(snapshot_fields(revision).get("description"), "<p>Server value</p>")

    def test_first_snapshot_uses_resolved_defaults_and_preserves_explicit_empty_values(self):
        definitions = [
            {"fieldname": "custom_scope", "fieldtype": "Select", "options": "\nInternal\nPublic", "default": "Internal"},
            {"fieldname": "custom_count", "fieldtype": "Int", "default": "4"},
            {"fieldname": "custom_checked", "fieldtype": "Check", "default": "1"},
        ]
        with custom_metadata(c.DOCUMENT, definitions):
            snapshot = self.prepare(self.parent())
            self.assertEqual({key: snapshot.get(key) for key in ("custom_scope", "custom_count", "custom_checked")},
                             {"custom_scope": "Internal", "custom_count": 4, "custom_checked": 1})
            cleared = self.prepare(self.parent(), {"custom_scope": "", "custom_count": 0, "custom_checked": False})
            self.assertIn("custom_scope", cleared)
            self.assertFalse(cleared["custom_scope"])
            self.assertEqual(cleared["custom_count"], 0)
            self.assertEqual(cleared["custom_checked"], 0)

    def test_published_first_default_survives_a_changed_default_and_zip_import(self):
        from werkzeug.wrappers import Request

        from dinext_dms import console, portability
        from dinext_dms.ingestion import ingest
        from dinext_dms.revisions import register_archive
        from dinext_dms.tests.fixtures import READER

        original = "<p>Internal scope</p>"
        with (
            custom_metadata(c.DOCUMENT, [{"fieldname": "description", "default": original}]) as meta,
            TemporaryDirectory() as directory,
            patch.object(portability, "_package_root", return_value=Path(directory)),
            patch.object(portability, "_import_session", return_value="synthetic-archive-session"),
        ):
            revision = ingest(filename="revision-default.txt", content=b"DMS metadata default test",
                              operation_id=frappe.generate_hash(length=24), title="DMS metadata default",
                              category=ARCHIVE_CATEGORY, company=COMPANY)
            register_archive(revision.name, frappe.generate_hash(length=24))
            meta.get_field("description").default = "<p>Public scope</p>"
            frappe.local.new_doc_templates.pop(c.DOCUMENT, None)
            self.assertEqual(console.get_creation_fields(ARCHIVE_CATEGORY, COMPANY)["values"]["description"],
                             "<p>Public scope</p>")
            frappe.set_user(READER)
            self.assertEqual(console.get_revision_fields(revision.document, revision.name)["values"]["description"], original)
            export = portability.export_package([{"document": revision.document, "revision": revision.name}])
            content = portability.download_package(export["package_id"]).data

            frappe.set_user(AUTHOR)
            request = Request.from_values(method="POST", data={"file": (BytesIO(content), "revision-default.zip")})
            with patch.object(frappe, "request", request):
                package = portability.preview_import()
            restored, = portability.confirm_import(package["package_id"], [
                {"document": revision.document, "version": "1", "company": COMPANY, "category": ARCHIVE_CATEGORY},
            ], frappe.generate_hash(length=24))["documents"]
            self.assertEqual(console.get_revision_fields(restored["document"], restored["revision"])["values"]["description"],
                             original)

    def test_declarative_conditions_apply_to_the_proposed_revision(self):
        definitions = [
            {"fieldname": "custom_stage", "fieldtype": "Select", "options": "\nReview\nClosed"},
            {"fieldname": "custom_ref", "fieldtype": "Data",
             "mandatory_depends_on": "eval:doc.custom_stage === 'Review' && !doc.only_me",
             "read_only_depends_on": "eval:doc.custom_stage === 'Closed'"},
        ]
        with custom_metadata(c.DOCUMENT, definitions):
            with self.assertRaises(frappe.MandatoryError):
                self.prepare(self.parent(), {"custom_stage": "Review"})
            with self.assertRaises(frappe.PermissionError):
                self.prepare(self.parent(), {"custom_stage": "Closed", "custom_ref": "draft"})
            self.assertEqual(self.prepare(self.parent(), {"custom_stage": "Review", "custom_ref": "ready"})["custom_ref"],
                             "ready")
            self.assertNotIn("custom_ref", fields.creation_payload(ARCHIVE_CATEGORY, COMPANY)["required"])

    def test_literal_membership_applies_to_create_edit_and_import(self):
        definitions = [
            {"fieldname": "custom_units", "fieldtype": "Int"},
            {"fieldname": "custom_ref", "fieldtype": "Data",
             "mandatory_depends_on": """eval:[1, "2", null, true].includes(doc.custom_units)"""},
        ]
        with custom_metadata(c.DOCUMENT, definitions):
            for importing in (False, True):
                with self.subTest(importing=importing), self.assertRaises(frappe.MandatoryError):
                    self.prepare(self.parent(), {"custom_units": 1}, importing=importing)
            self.assertEqual(self.prepare(self.parent(), {"custom_units": 2})["custom_units"], 2)
            with self.assertRaises(frappe.MandatoryError):
                fields.validate_values(self.parent(), {"custom_units": 1}, changes={"custom_units": 1},
                                       previous={"custom_units": 2, "custom_ref": None})

    def test_custom_field_save_rejects_unsupported_rule_with_translated_label(self):
        frappe.set_user("Administrator")
        with patch.object(frappe.local, "lang", "ru"), patch("frappe.translate.get_all_translations") as messages:
            messages.return_value = {"Synthetic Ref": "Ссылка для проверки"}
            condition = "eval:doc.category.includes('Archive')"
            for target, invalid in ((c.DOCUMENT, True), ("Note", False)):
                field = frappe.get_doc({"doctype": "Custom Field", "dt": target, "fieldtype": "Data",
                                        "label": "Synthetic Ref", "fieldname": "custom_synthetic_ref",
                                        "mandatory_depends_on": condition})
                from dinext_dms.document_fields import validate_field_metadata

                if invalid:
                    with self.assertRaisesRegex(frappe.ValidationError, "Ссылка для проверки"):
                        validate_field_metadata(field)
                else:
                    validate_field_metadata(field)

    def test_customize_form_rejects_unsupported_conditions_before_updating_metadata(self):
        frappe.set_user("Administrator")
        fieldname = "description"
        doctype = c.DOCUMENT
        original = frappe.get_meta(doctype).get_field(fieldname).mandatory_depends_on
        form = frappe.get_doc({"doctype": "Customize Form", "doc_type": doctype, "fields": [{
            "fieldname": fieldname, "fieldtype": "Text Editor", "label": "Synthetic description",
            "mandatory_depends_on": "eval:doc.category.toLowerCase()",
        }]})
        with self.assertRaisesRegex(frappe.ValidationError, "Synthetic description"):
            form.save_customization()
        self.assertEqual(frappe.get_meta(doctype).get_field(fieldname).mandatory_depends_on, original)

    def test_client_function_requires_an_explicit_standard_validator(self):
        definition = {"fieldname": "custom_guarded", "fieldtype": "Data",
                      "read_only_depends_on": "fn:dms_metadata_test_locked"}
        with custom_metadata(c.DOCUMENT, [definition]):
            with self.assertRaisesRegex(frappe.ValidationError, "dms_metadata_test_locked"):
                self.prepare(self.parent(), {"custom_guarded": "value"})
            frappe.set_user("Administrator")
            script = frappe.get_doc({
                "doctype": "Server Script", "name": "dms_metadata_test_locked", "script_type": "DocType Event",
                "reference_doctype": c.DOCUMENT, "doctype_event": "Before Save",
                "script": "if doc.custom_guarded == 'locked':\n    frappe.throw('DMS test validation')",
            }).insert()
            self.addCleanup(frappe.delete_doc, "Server Script", script.name, ignore_permissions=True)
            frappe.set_user(AUTHOR)
            with self.assertRaisesRegex(frappe.ValidationError, "DMS test validation"):
                self.prepare(self.parent(), {"custom_guarded": "locked"})
            self.assertEqual(self.prepare(self.parent(), {"custom_guarded": "accepted"})["custom_guarded"], "accepted")

    def test_import_accepts_portable_rows_but_uses_destination_computed_defaults(self):
        columns = [{"fieldname": "custom_amount", "fieldtype": "Int", "default": "8", "read_only": 1}]
        table = {"fieldname": "custom_lines", "fieldtype": "Table", "options": "Document Role Access"}
        with custom_metadata(c.DOCUMENT, [table]), custom_metadata(table["options"], columns):
            rows = [{"_row_id": "source-row", "role": "All", "custom_amount": 123}]
            saved = self.prepare(self.parent(), {"custom_lines": rows}, importing=True)["custom_lines"]
            self.assertEqual(saved[0]["role"], "All")
            self.assertEqual(saved[0]["custom_amount"], 8)
            self.assertNotEqual(saved[0]["_row_id"], "source-row")

    def test_field_conditions_use_frappe_numeric_types_before_comparing(self):
        with custom_metadata(c.DOCUMENT, [
            {"fieldname": "custom_units", "fieldtype": "Int"},
            {"fieldname": "custom_ref", "fieldtype": "Data", "mandatory_depends_on": "eval:doc.custom_units === 2"},
        ]):
            with self.assertRaises(frappe.MandatoryError):
                self.prepare(self.parent(), {"custom_units": "2"})

    def test_import_keeps_a_read_only_parent_default(self):
        with custom_metadata(c.DOCUMENT, [
            {"fieldname": "custom_controlled", "fieldtype": "Data", "read_only": 1, "default": "Local"},
        ]):
            self.assertEqual(self.prepare(self.parent(), {"custom_controlled": "Foreign"}, importing=True)
                             ["custom_controlled"], "Local")
            with self.assertRaises(frappe.PermissionError):
                self.prepare(self.parent(), {"custom_controlled": "Foreign"})

    def test_grid_edits_follow_row_identity_and_preserve_protected_values(self):
        table = {"fieldname": "custom_lines", "fieldtype": "Table", "options": "Document Role Access"}
        columns = [
            {"fieldname": "custom_units", "fieldtype": "Int", "default": "1"},
            {"fieldname": "custom_total", "fieldtype": "Currency", "read_only": 1, "default": "5"},
            {"fieldname": "custom_private", "fieldtype": "Data", "permlevel": 8},
        ]
        with custom_metadata(c.DOCUMENT, [table]), custom_metadata(table["options"], columns):
            parent = self.parent()
            parent.set("custom_lines", [
                {"role": "All", "custom_units": 2, "custom_total": 10, "custom_private": "first"},
                {"role": "Guest", "custom_units": 3, "custom_total": 15, "custom_private": "second"},
            ])
            parent.name = "DMS-METADATA"
            df = parent.meta.get_field("custom_lines")
            public = fields._shape({"custom_lines": df}, {}, {"custom_lines": df}, {"custom_lines": parent.custom_lines})
            self.assertIn("custom_lines", fields._creation_fields(parent, {}, right="write"))
            first, second = public["values"]["custom_lines"]
            self.assertNotIn("custom_private", first)
            self.assertEqual(first["custom_total"], 10)
            self.assertNotEqual(first["_row_id"], second["_row_id"])
            edits = [{"_row_id": second["_row_id"], "custom_units": 7},
                     {"_row_id": first["_row_id"], "custom_units": 0},
                     {"role": "All", "custom_units": 4}]
            saved = self.prepare(parent, {"custom_lines": edits})["custom_lines"]
            self.assertEqual([(row["custom_units"], row["custom_total"], row.get("custom_private")) for row in saved],
                             [(7, 15, "second"), (0, 10, "first"), (4, 5, None)])
            self.assertEqual([row["_row_id"] for row in saved[:2]], [second["_row_id"], first["_row_id"]])
            for update in ({"custom_private": "new"}, {"custom_total": 11}):
                with self.subTest(update=update), self.assertRaises(frappe.PermissionError):
                    self.prepare(parent, {"custom_lines": [{"_row_id": first["_row_id"], **update}]})
            for ids in (["missing"], [first["_row_id"], first["_row_id"]]):
                with self.subTest(ids=ids), self.assertRaises(frappe.ValidationError):
                    self.prepare(parent, {"custom_lines": [{"_row_id": row_id} for row_id in ids]})


class TestChildSnapshotSerialization(TestCase):
    def test_explicit_empty_default_is_distinct_from_an_absent_cell_in_a_snapshot(self):
        table = frappe._dict(fieldtype="Table", fieldname="custom_lines")
        field = frappe._dict(fieldtype="Data", fieldname="mark", default="Default")
        with patch.object(fields, "_columns", return_value={"mark": field}):
            cleared, absent = fields._table_value(table, [{"mark": None}, {}])
        self.assertIn("mark", cleared)
        self.assertIsNone(cleared["mark"])
        self.assertNotIn("mark", absent)
