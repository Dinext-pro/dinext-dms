import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import console
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed, seed_attachment_project


class TestConsole(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)

    def tearDown(self):
        frappe.set_user("Administrator")

    def make_tag(self):
        return (
            frappe.get_doc(
                {"doctype": "Document Tag", "tag_name": "DMS Console " + frappe.generate_hash(length=12)}
            )
            .insert()
            .name
        )

    def make_document(self, *, category=ARCHIVE_CATEGORY, project=None):
        identifier = frappe.generate_hash(length=20)
        frappe.set_user(AUTHOR)
        revision = ingest(
            title="DMS console " + identifier,
            filename="console.txt",
            content=identifier.encode(),
            operation_id=identifier,
            company=COMPANY,
            category=category,
            management_mode=c.ARCHIVE,
            primary_doctype="Project" if project else None,
            primary_name=project,
        )
        register_archive(revision.name, frappe.generate_hash(length=20))
        return revision

    def test_tags_match_all_and_mutation_requires_edit_access(self):
        first_tag, second_tag = self.make_tag(), self.make_tag()
        first, second = self.make_document(), self.make_document()
        console.update_tags(first.document, add=[first_tag, second_tag])
        console.update_tags(second.document, add=[first_tag])
        frappe.set_user(READER)
        matched = console.list_documents({"tags": [first_tag, second_tag]})
        self.assertEqual([row["document"] for row in matched["items"]], [first.document])
        self.assertEqual(matched["items"][0]["filename"], "console.txt")
        self.assertTrue(matched["items"][0]["document_date"])
        self.assertCountEqual([row["name"] for row in matched["items"][0]["tags"]], [first_tag, second_tag])
        with self.assertRaises(frappe.PermissionError):
            console.update_tags(first.document, remove=[second_tag])
        frappe.set_user(AUTHOR)
        console.update_tags(first.document, remove=[second_tag])
        self.assertEqual(console.get_document(first.document)["effective"]["name"], first.name)
        self.assertEqual(console.list_documents({"tags": [first_tag, second_tag]})["items"], [])

    def test_saved_views_are_owner_scoped_and_revalidated(self):
        category = frappe.get_doc(
            {
                "doctype": c.CATEGORY,
                "category_name": "DMS View " + frappe.generate_hash(length=12),
                c.CATEGORY_MODE: c.ARCHIVE,
                "roles_with_access": [{"role": c.READER}],
            }
        ).insert()
        self.make_document(category=category.name)
        frappe.set_user(READER)
        filters = {"categories": [category.name], "scope": "archive", "company": COMPANY, "view_mode": "list"}
        view_name = "DMS console view " + frappe.generate_hash(length=12)
        first = console.save_saved_view(view_name, filters)
        saved = console.save_saved_view(view_name, {**filters, "query": "DMS console"})
        self.assertEqual(saved["name"], first["name"])

        def matching_views():
            return [row for row in console.list_saved_views() if row["view_name"] == view_name]

        self.assertEqual(matching_views(), [saved])
        frappe.set_user(AUTHOR)
        self.assertEqual(matching_views(), [])
        with self.assertRaises(frappe.DoesNotExistError):
            console.delete_saved_view(saved["name"])

        frappe.set_user("Administrator")
        category.set("roles_with_access", [])
        category.save()
        frappe.set_user(READER)
        self.assertIsNone(matching_views()[0]["filters"])
        self.assertEqual(
            console.list_documents(saved["filters"]), {"items": [], "next": None, "unavailable": True}
        )
        console.delete_saved_view(saved["name"])
        self.assertEqual(matching_views(), [])

    def test_direct_detail_and_tags_follow_project_access(self):
        tag = self.make_tag()
        project = seed_attachment_project("DMS console " + frappe.generate_hash(length=12))
        revision = self.make_document(project=project)
        console.update_tags(revision.document, add=[tag])
        self.assertEqual(console.get_document(revision.document)["effective"]["name"], revision.name)
        frappe.set_user(READER)
        self.assertEqual(console.list_documents({"tags": [tag]})["items"], [])
        with self.assertRaises((frappe.DoesNotExistError, frappe.PermissionError)):
            console.get_document(revision.document)

        frappe.set_user("Administrator")
        missing_project = "missing-" + frappe.generate_hash(length=14)
        frappe.db.set_value(c.DOCUMENT, revision.document, c.TARGET_NAME, missing_project)
        with self.assertRaises(frappe.DoesNotExistError):
            console.get_document(revision.document)
        self.assertNotIn(missing_project, str(frappe.local.message_log))
