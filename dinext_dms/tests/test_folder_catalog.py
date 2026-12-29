"""Folder ordering, scope, private paths and revision-aware previews on the real catalog."""
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.database.mariadb.schema import MariaDBTable
from frappe.tests.utils import FrappeTestCase

from dinext_dms import catalog, console, constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.tests.fixtures import set_workflow_request
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed
from dinext_dms.tests.test_thumbnails import sample_pdf


class TestFolderCollagePagination(TestCase):
    def test_a_full_collage_no_longer_scans_its_files_when_a_sibling_is_empty(self):
        from dinext_dms.folder_catalog import FolderBrowser

        browser = object.__new__(FolderBrowser)
        browser.tree = Mock(rows={"Large": object(), "Empty": object()})
        browser.tree.location.side_effect = lambda name: name
        browser.tree.policy.resolve.side_effect = lambda name: name
        browser.ancestors = lambda name: (name,)
        items = [{"folder_id": folder, "thumbnails": []} for folder in browser.tree.rows]
        large_page = [{"name": f"revision-{index}", "physical_folder": "Large"} for index in range(50)]
        with patch.object(catalog, "list_documents", side_effect=[
            {"items": large_page, "next": 50, "next_scan": 50},
            {"items": [], "next": None},
        ]) as list_documents:
            browser._collages(items, {})
        self.assertEqual(len(items[0]["thumbnails"]), 4)
        self.assertEqual(items[1]["thumbnails"], [])
        self.assertEqual(set(list_documents.call_args.kwargs["physical_folders"]), {"Empty"})
        self.assertEqual(list_documents.call_args.kwargs["start"], 0)


class TestFolderCatalog(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        self.root = self.folder("DMS-LOCAL-DEMO catalog " + frappe.generate_hash(length=10))

    def folder(self, title, parent="Home", marked=True, private=False):
        return frappe.get_doc({
            "doctype": "File", "file_name": title, "folder": parent, "is_folder": 1,
            "is_private": int(private), "custom_dinext_is_dms": int(marked),
        }).insert().name

    def document(self, title, folder=None, pdf=False):
        filename = "catalog.pdf" if pdf else "catalog.txt"
        revision = ingest(
            filename=filename, content=sample_pdf() if pdf else title.encode(),
            title=title, operation_id=frappe.generate_hash(length=20), company=COMPANY,
            category=ARCHIVE_CATEGORY, field_values={"folder": folder} if folder else {},
        )
        register_archive(revision.name, frappe.generate_hash(length=20))
        return revision

    def page(self, folder=None, **filters):
        return console.list_documents({"folder_mode": True, "folder": self.root if folder is None else folder, **filters})

    def test_document_folder_index_survives_schema_sync(self):
        table = MariaDBTable(c.DOCUMENT)
        table.setup_table_columns()
        folder = table.columns["folder"]

        self.assertTrue(folder.set_index)
        self.assertIsNotNone(frappe.db.get_column_index(table.table_name, "folder"))

        folder.build_for_alter_table(table.current_columns["folder"])
        self.assertNotIn(folder, table.drop_index)
        self.assertNotIn(folder, table.add_index)

    def test_saved_folder_is_restored_and_an_unavailable_view_fails_closed(self):
        view = console.save_saved_view("Catalog " + frappe.generate_hash(), {"folder_mode": True, "folder": self.root})
        self.assertEqual(view["filters"].get("folder"), self.root)
        self.assertTrue(view["filters"].get("folder_mode"))
        self.assertEqual(next(v for v in console.list_saved_views() if v["name"] == view["name"])["filters"], view["filters"])
        frappe.db.set_value("File", self.root, "custom_dinext_is_dms", 0)
        self.assertIsNone(next(v for v in console.list_saved_views() if v["name"] == view["name"])["filters"])
        self.assertEqual(self.page()["items"], [])
        self.assertTrue(self.page()["unavailable"])

    def test_saved_view_cannot_open_a_different_folder_reusing_its_path(self):
        from dinext_dms.folders import manage_folder

        child = self.folder("Same name", self.root)
        saved = console.save_saved_view("Folder identity " + frappe.generate_hash(), {"folder_mode": True, "folder": child})
        parent = manage_folder("update", folder=self.root, title="Renamed " + frappe.generate_hash())["name"]
        child = parent + "/Same name"
        view = next(v for v in console.list_saved_views() if v["name"] == saved["name"])
        self.assertEqual(view["filters"]["folder"], child)
        manage_folder("delete", folder=child)
        self.assertEqual(self.folder("Same name", parent), child)
        view = next(v for v in console.list_saved_views() if v["name"] == saved["name"])
        self.assertIsNone(view["filters"])
        self.assertTrue(view["folder_unavailable"])

    def test_only_marked_folders_at_their_nearest_visible_parent(self):
        middle = self.folder("Unmarked", self.root, marked=False)
        deep = self.folder("Also unmarked", middle, marked=False)
        child = self.folder("Displayed", deep)
        rows = self.page()["items"]
        self.assertEqual([r["folder_id"] for r in rows if r.get("is_folder")], [child])
        self.assertEqual(self.page(child)["items"], [])
        self.assertEqual([c["name"] for c in self.page(child)["breadcrumbs"]], [self.root, child])

    def test_all_sorts_folders_first_and_pages_are_contiguous(self):
        children = [self.folder(label, self.root) for label in ("Zulu", "Éclair", "Foxtrot")]
        # A skipped physical parent places two equal titles in the same displayed folder.
        skipped = self.folder("Unmarked parent", self.root, marked=False)
        children.append(self.folder("Foxtrot", skipped))
        for child in children:
            frappe.db.set_value("File", child, {"modified": "2026-01-01", "creation": "2026-01-01"}, update_modified=False)
        documents = [self.document(n, self.root).document for n in ("Zulu", "Alpha", "Beta")]
        for option in sorted(catalog.SORT_OPTIONS):
            with self.subTest(sort=option), patch.object(console, "console_page_size", return_value=len(children) if option == "title_desc" else 2):
                settings = {"folder_mode": True, "folder": self.root, "sort_by": option}
                items, offset, token = [], 0, ""
                while True:
                    page = console.list_documents(settings, start=offset, cursor=token)
                    items.extend(page["items"])
                    if page["next"] is None:
                        break
                    self.assertGreater(page["next"], offset)
                    offset, token = page["next"], page.get("next_cursor", "")
                field, direction = {**catalog.REVISION_ORDERS, **catalog.DOCUMENT_ORDERS}[option]
                order_by = (f"{field} {direction}, name {direction}" if option in catalog.DOCUMENT_ORDERS
                            else f"file_name {direction}, name asc")
                order = frappe.get_all("File", {"name": ("in", children)}, pluck="name", order_by=order_by)
                self.assertEqual([r["folder_id"] for r in items[:len(children)]], order)
                self.assertCountEqual([r["document"] for r in items[len(children):]], documents)

    def test_search_filters_descendants_and_keeps_an_unreadable_path_out_of_responses(self):
        marker = "Needle" + frappe.generate_hash(length=7)
        child = self.folder(marker, self.root)
        private = self.folder("Private " + marker, self.root, private=True)
        hidden = self.folder("Hidden marked child", private)
        inside = self.document(marker + " inside", child)
        secret = self.document(marker + " accessible by Document", hidden)
        outside = self.document(marker + " outside")
        frappe.set_user(READER)
        local = self.page(query=marker)
        self.assertEqual([r["folder_id"] for r in local["items"] if r.get("is_folder")], [child])
        self.assertEqual([r["document"] for r in local["items"] if not r.get("is_folder")], [inside.document])
        global_hits = self.page("", query=marker)
        self.assertCountEqual([r["document"] for r in global_hits["items"] if not r.get("is_folder")],
                              [inside.document, secret.document, outside.document])
        self.assertNotIn(private, frappe.as_json(global_hits))
        self.assertNotIn(hidden, frappe.as_json(global_hits))
        self.assertTrue(self.page(hidden)["unavailable"])
        self.assertEqual(self.page(query=outside.document)["items"], [])
        frappe.set_user("Administrator")
        tag = [frappe.get_doc(doctype="Document Tag", tag_name=marker, is_active=1).insert().name]
        console.update_tags(inside.document, add=tag)
        frappe.set_user(READER)
        filtered = self.page(tags=tag)["items"]
        self.assertEqual([r["folder_id"] for r in filtered if r.get("is_folder")], [child])
        self.assertEqual([r["document"] for r in filtered if not r.get("is_folder")], [inside.document])

    def test_folder_follows_activation_date_or_stays_put_after_a_rejection(self):
        from frappe.utils import add_days, getdate
        from dinext_common.workflow_approval.api import vote
        from dinext_dms import api, release
        from dinext_dms.tests.fixtures import REVIEWER_1
        from dinext_dms.workflow_setup import ASSIGNED_APPROVAL

        a, b = self.folder("In effect", self.root), self.folder("After review", self.root)
        category = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": "Folder cycle " + frappe.generate_hash(length=10),
            c.APPROVAL_SELECTION_POLICY: "Enabled", "roles_with_access": [{"role": c.READER}],
            "custom_dinext_full_roles": [{"role": c.READER}],
        }).insert().name
        date = add_days(getdate(), 2)
        for decision in (c.APPROVE_ACTION, c.REJECT_ACTION):
            with self.subTest(decision=decision):
                frappe.set_user(AUTHOR)
                v1 = ingest(title="Published folder", filename="v1.txt", content=b"Published",
                            operation_id=frappe.generate_hash(), company=COMPANY, category=category,
                            field_values={"folder": a})
                register_archive(v1.name, frappe.generate_hash())
                v2 = ingest(title="Proposed folder", filename="v2.txt", content=b"Proposed",
                            document=v1.document, operation_id=frappe.generate_hash(),
                            field_values={"folder": b, c.EFFECTIVE_DATE: str(date),
                                          c.APPROVAL_USERS: [{"user": REVIEWER_1}]})
                set_workflow_request(v2, c.REVIEW_REQUESTED)
                api.request_review(v2.name, frappe.generate_hash(), ASSIGNED_APPROVAL)
                frappe.set_user(REVIEWER_1)
                tasks = self.page(b, my_approvals=True, query=v1.document)["items"]
                self.assertEqual([row["name"] for row in tasks], [v2.name])
                task = frappe.db.get_value("Workflow Task", {"reference_name": v2.name, "status": "Working",
                                                              "approver": REVIEWER_1}, "name")
                vote(task, action=decision, comment="Folder acceptance", request_id=frappe.generate_hash())
                frappe.set_user(READER)
                self.assertEqual([row["name"] for row in self.page(a, query=v1.document)["items"]], [v1.name])
                self.assertEqual(self.page(b, query=v1.document)["items"], [])
                if decision == c.APPROVE_ACTION:
                    frappe.set_user("Administrator")
                    with patch.object(release, "getdate", side_effect=lambda value=None: getdate(value) if value else date):
                        self.assertTrue(release.activate_revision(v2.name))
                    frappe.set_user(READER)
                    self.assertEqual(self.page(a, query=v1.document)["items"], [])
                    self.assertEqual([row["name"] for row in self.page(b, query=v1.document)["items"]], [v2.name])

    def test_folder_search_scopes_semantic_candidates_before_ranking(self):
        from dinext_dms import semantic
        from dinext_dms.rag_config import EmbeddingConfig

        nested = self.folder("Access Policy", self.root)
        inside = self.document("Embedding candidate", nested)
        outside = self.document("Outside semantic candidate")
        second = self.document("Zebra candidate", nested)
        scoped = {"folder_mode": True, "folder": self.root, "query": "access policy", "sort_by": "title_desc"}
        candidates = {row["document"] for row in semantic._eligible(semantic.parse_filters(scoped))}
        self.assertEqual(candidates, {inside.document, second.document})

        # A stale hit from outside the folder is checked independently at the console boundary.
        hits = [semantic.binding(row.document, row.name, effective=True) for row in (outside, inside, second)]
        config = EmbeddingConfig(document_model="document", query_model="query")
        with (
            patch.object(semantic, "configured", return_value=True),
            patch.object(semantic, "get_config", return_value=config),
            patch.object(semantic, "ranked_documents", return_value=hits) as rank,
            patch.object(console, "console_page_size", return_value=1),
        ):
            page = console.semantic_documents(scoped)
            self.assertEqual([row["folder_id"] for row in page["items"]], [nested])
            page = console.semantic_documents(scoped, start=page["next"], cursor=page["next_cursor"])
            self.assertEqual([row["document"] for row in page["items"]], [second.document])
            page = console.semantic_documents(scoped, start=page["next"], cursor=page["next_cursor"])
            self.assertEqual([row["document"] for row in page["items"]], [inside.document])
            self.assertIsNone(page["next"])
            rank.assert_called_once()

    def test_collages_and_working_scope_follow_the_selected_revision(self):
        a = self.folder("A", self.root)
        b = self.folder("B", self.root)
        frappe.set_user(AUTHOR)
        v1 = self.document("Folder snapshot", a, pdf=True)
        v2 = ingest(filename="v2.pdf", content=sample_pdf((0, 96, 0)), title="Working proof",
                    document=v1.document, field_values={"folder": b}, operation_id=frappe.generate_hash())
        self.assertEqual([i["name"] for i in self.page(b, scope="working")["items"]], [v2.name])
        folders = {r["folder_id"]: r for r in self.page(scope="working")["items"] if r.get("is_folder")}
        self.assertIn(v2.name, str(folders[b]["thumbnails"]))
        self.assertEqual(folders[a]["thumbnails"], [])
        frappe.set_user(READER)
        folders = {r["folder_id"]: r for r in self.page()["items"]}
        self.assertIn(v1.name, str(folders[a]["thumbnails"]))
        self.assertNotIn(v2.name, frappe.as_json(folders))
        self.assertEqual(folders[b]["thumbnails"], [])
        self.assertEqual(self.page(b, scope="working")["items"], [])
        self.assertEqual([i["name"] for i in self.page(a)["items"]], [v1.name])
