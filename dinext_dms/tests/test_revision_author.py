import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import console, constants as c, document_desk
from dinext_dms.access import permission_user
from dinext_dms.tests.fixtures import seed_revision_author_scenario


class TestRevisionAuthor(FrappeTestCase):
    def test_layout_uses_an_explicit_hidden_tab_and_a_virtual_read_only_author(self):
        meta = frappe.get_meta(c.DOCUMENT)
        expected = [field.fieldname for field in meta.fields]
        self.assertEqual(expected[0], c.DOCUMENT_DATA_TAB)
        self.assertEqual(meta.fields[0].label, "Data")
        self.assertTrue(meta.fields[0].hidden)
        self.assertEqual(meta.get_field("tab_details").label, "Details")
        self.assertFalse(meta.get_field("tab_details").hidden)
        self.assertEqual(expected[expected.index("title") + 1], c.REVISION_AUTHOR)
        self.assertTrue(meta.get_field(c.REVISION_AUTHOR).is_virtual)
        self.assertTrue(meta.get_field(c.REVISION_AUTHOR).read_only)

    def test_author_projection_and_search_follow_the_readable_revision(self):
        from dinext_common.portal.language import SearchQuery

        from dinext_dms.portal_search import search as desk_search

        data = seed_revision_author_scenario()
        document = data["document"]
        with permission_user(data["author"]):
            for revision, label in ((data["effective"], data["fullName"]), (data["working"], data["alternate"])):
                fields = console.get_revision_fields(document, revision)
                self.assertEqual(fields["values"][c.REVISION_AUTHOR], label)
                self.assertNotIn(c.REVISION_AUTHOR, fields["editable"])
                self.assertNotIn(c.REVISION_AUTHOR, fields["new_revision_fields"])

            parent, _ = document_desk.form_document(document)
            self.assertEqual(parent[c.REVISION_AUTHOR], data["fullName"])

            for query in (data["fullName"].upper(), data["author"].upper()):
                rows = console.list_documents({"query": query})["items"]
                match = next(row for row in rows if row.get("document") == document)
                self.assertEqual(match["name"], data["effective"])
                self.assertEqual(match["category"], data["category"])
                self.assertEqual(match["snippet"], data["fullName"])
                visible = next(row for row in desk_search(SearchQuery(query)) if row["name"] == document)
                self.assertIn(f"revision={data['effective']}", visible["route"])
                self.assertEqual(visible["summary"], f"{data['category']} · {data['fullName']}")

            rows = console.list_documents({"query": data["alternate"].upper(), "scope": "working"})["items"]
            match = next(row for row in rows if row.get("document") == document)
            self.assertEqual(match["name"], data["working"])
            self.assertEqual(match["snippet"], data["alternate"])

        with permission_user(data["reader"]):
            self.assertTrue(any(row["name"] == document for row in desk_search(SearchQuery(data["author"]))))
            self.assertFalse(any(row["name"] == document for row in desk_search(SearchQuery(data["alternate"]))))
            rows = console.list_documents({"query": data["alternate"], "scope": "working"})["items"]
            self.assertFalse(any(row.get("document") == document for row in rows))
            with self.assertRaises(frappe.PermissionError):
                console.get_revision_fields(document, data["working"])
