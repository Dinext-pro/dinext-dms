from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils.file_manager import save_file

from dinext_dms import access, catalog, chat, console
from dinext_dms import constants as c
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.target_picker import search_types
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed, seed_attachment_project
from dinext_dms.trash import move_to_trash
from dinext_dms.versions import version_filters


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

    def make_document(self, *, category=ARCHIVE_CATEGORY, project=None, document_number=None):
        identifier = frappe.generate_hash(length=20)
        frappe.set_user(AUTHOR)
        revision = ingest(
            title="DMS console " + identifier,
            document_number=document_number,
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

    def test_new_document_number_follows_the_document_naming_rule(self):
        token = frappe.generate_hash(length=10)
        title = "DMS numbering " + token
        prefix = "DMS-" + token + "-"
        rule = frappe.get_doc({
            "doctype": "Document Naming Rule",
            "document_type": c.DOCUMENT,
            "prefix": prefix,
            "prefix_digits": 4,
            "priority": 100,
            "conditions": [{"field": "title", "condition": "=", "value": title}],
        }).insert()
        # Frappe rolls back at class teardown. Remove the fixture before another test
        # can repopulate the shared naming-rule map with this uncommitted row.
        self.addCleanup(frappe.delete_doc, rule.doctype, rule.name, ignore_permissions=True)
        frappe.set_user(AUTHOR)
        values = {
            "title": title, "filename": "numbering.txt", "content": b"Synthetic document numbering",
            "operation_id": frappe.generate_hash(length=20), "company": COMPANY, "category": ARCHIVE_CATEGORY,
        }

        revision = ingest(**values)

        self.assertEqual(revision.document, prefix + "0001")
        self.assertEqual(revision.document_number, revision.document)
        self.assertEqual(frappe.parse_json(revision.metadata_snapshot)["document_number"], revision.document)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, revision.document, "document_code"), revision.document)
        self.assertEqual(ingest(**values).name, revision.name)
        self.assertEqual(frappe.db.get_value(rule.doctype, rule.name, "counter"), 1)
        frappe.set_user(READER)
        with patch("dinext_dms.semantic.ranked_documents") as model:
            filters = {"folder_mode": True}
            missing = console.semantic_documents(filters | {"query": "id:" + prefix + "9999"})
            for identifier in (revision.document, revision.name):
                self.assertEqual(console.semantic_documents(filters | {"query": "id:" + identifier}), missing)
            self.assertEqual(missing, {
                "items": [], "next": None, "exact_match": True, "page_size": console.console_page_size(),
            })
            missing_without_prefix = console.list_documents(filters | {"query": prefix + "9999"})
            for identifier in (revision.document, revision.name):
                self.assertEqual(console.list_documents(filters | {"query": identifier}), missing_without_prefix)
            self.assertNotIn("exact_match", missing_without_prefix)
            model.assert_not_called()
        frappe.set_user(AUTHOR)
        register_archive(revision.name, frappe.generate_hash(length=20))
        with patch("dinext_dms.semantic.ranked_documents") as model:
            for phrase in (revision.document.lower(), "id:" + revision.document.upper(), "id:" + revision.name):
                page = console.semantic_documents({"query": phrase})
                self.assertTrue(page["exact_match"])
                self.assertEqual([row["name"] for row in page["items"]], [revision.name])
            unknown = console.semantic_documents({"query": "id:" + prefix + "9999"})
            self.assertEqual(unknown["items"], [])
            self.assertEqual(console.list_documents({"query": prefix})["items"][0]["name"], revision.name)
            model.assert_not_called()

    def test_business_record_is_reused_only_during_one_catalog_call(self):
        project = seed_attachment_project("DMS Console scoped target " + frappe.generate_hash(length=10))
        revisions = [self.make_document(project=project) for _ in range(2)]
        documents = {row.document for row in revisions}
        previous = None
        for actor in (AUTHOR, AUTHOR, "Administrator"):
            frappe.set_user(actor)
            with patch.object(access, "target_permission", wraps=access.target_permission) as check:
                result = catalog.list_documents(target_doctype="Project", target_name=project)
            self.assertEqual({row["document"] for row in result["items"]}, documents)
            checked = [call.args for call in check.call_args_list if call.args[0].name == project]
            self.assertGreaterEqual(len(checked), 3)
            first = checked[0][0]
            for target, user, permission in checked:
                self.assertIs(target, first)
                self.assertEqual((user, permission), (actor, "read"))
            self.assertIsNot(first, previous)
            previous = first
        self.assertIsNot(access.check_target("Project", project, user="Administrator"), previous)
        self.assertIsNone(access.check_target("Project", project, user="Administrator", creation="2000-01-01"))

    def test_list_and_sidebar_reuse_loaded_documents_during_permission_checks(self):
        project = seed_attachment_project("DMS Console scoped card " + frappe.generate_hash(length=10))
        frappe.share.add("Project", project, READER, read=1)
        revision = self.make_document(project=project)
        frappe.set_user(READER)
        for method, kwargs in (
            (console.list_documents, {"filters": {"query": revision.document}}),
            (console.open_document, {"document": revision.document, "sidebar": 1}),
        ):
            with self.subTest(method=method.__name__), patch.object(frappe, "get_doc", wraps=frappe.get_doc) as load:
                result = method(**kwargs)
                if "items" in result:
                    self.assertEqual([row["name"] for row in result["items"]], [revision.name])
                else:
                    self.assertEqual(result["selected_revision"], revision.name)
                for doctype, name in ((c.DOCUMENT, revision.document), ("Project", project)):
                    reads = [call for call in load.call_args_list if call.args[:2] == (doctype, name)]
                    self.assertEqual(len(reads), 1, doctype)

    def test_catalog_search_reads_current_ocr_without_loading_unmatched_cards(self):
        tag = self.make_tag()
        matching, other = [self.make_document() for _ in range(2)]
        for revision in (matching, other):
            console.update_tags(revision.document, add=[tag])
        phrase = '"Synthetic railroad inspection"'
        frappe.db.set_value(
            c.VERSION, version_filters(matching.document, name=matching.source_version_id), "ocr_content", phrase.strip('"'),
        )
        frappe.set_user(READER)
        with patch.object(frappe, "get_doc", wraps=frappe.get_doc) as load:
            result = console.list_documents({"query": phrase, "tags": [tag]})
        self.assertEqual([(row["name"], row["snippet"]) for row in result["items"]],
                         [(matching.name, phrase.strip('"'))])
        self.assertFalse(any(call.args[:2] == (c.DOCUMENT, other.document) for call in load.call_args_list))

    def test_related_filter_and_form_menu_follow_the_same_visible_records(self):
        project = seed_attachment_project("DMS related view " + frappe.generate_hash(length=10))
        frappe.share.add("Project", project, READER, read=1)
        registered = self.make_document(project=project)
        self.make_document()
        draft = ingest(
            title="Linked working revision", filename="draft.txt", content=b"draft for related filter",
            operation_id=frappe.generate_hash(length=20), company=COMPANY, category=ARCHIVE_CATEGORY,
            management_mode=c.ARCHIVE,
        )
        catalog.link(draft.document, "Project", project)
        context = {"target_doctype": "Project", "target_name": project}
        selected = {**context, "scope": "related", "sort_by": "title_asc"}
        self.assertEqual(
            {item["name"] for item in console.list_documents(selected)["items"]},
            {draft.name, registered.name},
        )
        self.assertCountEqual(
            [item["name"] for item in console.list_documents({**selected, "scope": "effective"})["items"]],
            [draft.name, registered.name],
        )
        self.assertEqual(
            [item["name"] for item in catalog.list_documents(scope="effective", **context)["items"]],
            [registered.name],
        )

        frappe.set_user(READER)
        self.assertTrue(console.has_related_documents(**context))
        self.assertEqual([row["name"] for row in console.list_documents(selected)["items"]], [registered.name])
        saved = console.save_saved_view("DMS related " + frappe.generate_hash(length=10), selected)

        frappe.set_user("Administrator")
        frappe.share.remove("Project", project, READER)
        frappe.set_user(READER)
        self.assertFalse(console.has_related_documents(**context))
        self.assertEqual(console.list_documents(selected), {
            "items": [], "next": None, "unavailable": True, "page_size": console.console_page_size(),
        })
        self.assertIsNone(next(row["filters"] for row in console.list_saved_views() if row["name"] == saved["name"]))

    def test_default_catalog_includes_readable_unpublished_documents(self):
        tag = self.make_tag()
        effective = self.make_document()
        draft = ingest(
            title="DMS unpublished example", filename="draft.txt", content=b"Synthetic draft",
            operation_id=frappe.generate_hash(length=20), company=COMPANY, category=ARCHIVE_CATEGORY,
        )
        for revision in (effective, draft):
            console.update_tags(revision.document, add=[tag])
        replacement = ingest(
            document=effective.document, title="DMS working replacement", filename="working.txt",
            content=b"Synthetic replacement", operation_id=frappe.generate_hash(length=20),
        )
        frappe.db.set_value(
            c.VERSION, version_filters(draft.document, name=draft.source_version_id),
            "ocr_content", "unpublishedocr",
        )
        filters = {"tags": [tag], "sort_by": "title_asc"}

        def names(**more):
            return [row["name"] for row in console.list_documents({**filters, **more})["items"]]

        self.assertEqual(names(), [effective.name, draft.name])
        self.assertEqual(names(scope="working"), [draft.name, replacement.name])
        self.assertEqual(names(query="unpublished example -unpublishedocr"), [draft.name])
        self.assertEqual(names(query="unpublishedocr"), [])
        self.assertEqual(names(query=f"id:{draft.document}"), [draft.name])
        with patch.object(console, "console_page_size", return_value=1):
            first = console.list_documents(filters, cursor="")
            self.assertEqual(first["next"], 1)
            second = console.list_documents(filters, start=first["next"], cursor=first.get("next_cursor"))
        self.assertEqual([row["name"] for row in first["items"] + second["items"]], [effective.name, draft.name])
        self.assertIsNone(second["next"])

        frappe.set_user(READER)
        self.assertEqual(names(), [effective.name])
        self.assertEqual(names(scope="working"), [])
        self.assertEqual(names(query=f"id:{draft.document}"), [])

    def test_working_and_processing_errors_filter_the_same_selected_revision(self):
        effective = self.make_document()
        working = ingest(
            document=effective.document, title="Working copy", filename="working.txt", content=b"Working",
            operation_id=frappe.generate_hash(length=20),
        )
        criteria = {"query": effective.document}

        def revisions(**filters):
            return [row["name"] for row in console.list_documents({**criteria, **filters})["items"]]

        self.assertEqual(revisions(), [effective.name])
        self.assertEqual(revisions(scope="working"), [working.name])
        self.assertEqual(revisions(processing_errors=True), [])
        self.assertEqual(revisions(scope="working", processing_errors=True), [])
        frappe.db.set_value(c.VERSION, version_filters(working.document, name=working.source_version_id), "preview_status", "Failed")
        self.assertEqual(revisions(processing_errors=True), [])
        self.assertEqual(revisions(scope="working", processing_errors=True), [working.name])
        frappe.db.set_value(c.VERSION, version_filters(effective.document, name=effective.source_version_id), "ocr_status", "Failed")
        self.assertEqual(revisions(processing_errors=True), [effective.name])
        self.assertEqual(revisions(scope="processing_errors"), [effective.name])
        frappe.set_user(READER)
        self.assertEqual(revisions(scope="working", processing_errors=True), [])

    def test_related_type_picker_matches_files_and_the_active_catalog(self):
        def suggestions(needle, purpose="filter"):
            return search_types("DocType", needle, "name", 0, 50, {"purpose": purpose})

        with patch("dinext_dms.target_picker.allowed_link_doctypes", return_value=set()):
            self.assertIn(("Integration Request",), suggestions("Integration Request", "link"))
        self.assertNotIn(("Integration Request",), suggestions("Integration Request"))

        category = frappe.get_doc({
            "doctype": c.CATEGORY,
            "category_name": "DMS related type " + frappe.generate_hash(length=12),
            "roles_with_access": [{"role": c.EDITOR}],
            "custom_dinext_full_roles": [{"role": c.EDITOR}],
        }).insert()
        note = frappe.get_doc({
            "doctype": "Note", "title": "DMS-LOCAL-DEMO type picker " + frappe.generate_hash(length=12),
        }).insert()
        source = save_file("related.txt", b"DMS type picker", "Note", note.name, is_private=1)
        frappe.set_user(READER)
        reader_before = suggestions("Note")
        frappe.set_user("Administrator")
        revision = ingest(
            title="DMS type picker draft", filename="draft.txt", content=b"DMS type picker",
            company=COMPANY, category=category.name, operation_id=frappe.generate_hash(length=20),
        )
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value={"Note", "File"}):
            catalog.link(revision.document, "File", source.name)
        self.assertIn(("Note",), suggestions("Note"))
        self.assertIn(("Company",), suggestions("Company"))
        self.assertEqual(console.list_documents({
            "scope": "related", "related_records": [{"doctype": "Note", "name": note.name}],
        })["items"][0]["name"], revision.name)
        frappe.set_user(READER)
        self.assertEqual(suggestions("Note"), reader_before)

        frappe.set_user("Administrator")
        move_to_trash(revision.document)
        self.assertIn(("Note",), suggestions("Note", "trash_filter"))

    def test_related_records_match_across_types_and_recheck_saved_filter_access(self):
        project = seed_attachment_project("DMS filter first " + frappe.generate_hash(length=10))
        other = seed_attachment_project("DMS filter second " + frappe.generate_hash(length=10))
        frappe.share.add("Project", project, READER, read=1)
        frappe.share.add("Project", other, READER, read=1)
        task = frappe.get_doc({
            "doctype": "Task", "subject": "DMS filter " + frappe.generate_hash(length=10), "project": project,
        }).insert()
        frappe.share.add("Task", task.name, READER, read=1)
        first = self.make_document(project=project)
        second = self.make_document(project=other)
        excluded = self.make_document(project=project)
        frappe.set_user("Administrator")
        catalog.link(first.document, "Task", task.name)
        catalog.link(second.document, "Task", task.name, revision=second.name, relation="Evidence")
        tag = self.make_tag()
        for row in (first, second, excluded):
            console.update_tags(row.document, add=[tag])

        records = [
            {"doctype": "Project", "name": project},
            {"doctype": "Project", "name": other},
            {"doctype": "Task", "name": task.name},
            {"doctype": "Company", "name": COMPANY},
        ]
        filters = {"related_records": records, "scope": "related", "tags": [tag], "sort_by": "title_asc"}
        frappe.set_user(READER)
        self.assertCountEqual(
            [row["name"] for row in console.list_documents(filters)["items"]], [first.name, second.name]
        )
        saved = console.save_saved_view("DMS filters " + frappe.generate_hash(length=12), filters)
        self.assertEqual(saved["filters"]["related_records"], records)
        conversation = chat.open_session(filters=filters)["session"]
        self.assertTrue(chat.get_session(conversation)["session"])
        self.assertEqual(console.list_documents({**filters, "scope": "working"})["items"], [])
        self.assertCountEqual(
            [row["name"] for row in console.list_documents({
                "company": COMPANY, "target_doctype": "Project", "target_name": project, "tags": [tag],
            })["items"]], [first.name, excluded.name]
        )

        frappe.set_user("Administrator")
        frappe.share.remove("Task", task.name, READER)
        frappe.set_user(READER)
        self.assertEqual(console.list_documents(filters), {
            "items": [], "next": None, "unavailable": True, "page_size": console.console_page_size(),
        })
        self.assertIsNone(next(row["filters"] for row in console.list_saved_views() if row["name"] == saved["name"]))
        with self.assertRaises(frappe.PermissionError):
            chat.get_session(conversation)

    def test_unlink_keeps_primary_context_and_evidence(self):
        project = seed_attachment_project("DMS unlink " + frappe.generate_hash(length=10))
        frappe.share.add("Project", project, READER, read=1)
        revision = self.make_document(project=project)
        other = self.make_document()
        ordinary = catalog.link(revision.document, "Project", project)
        evidence = catalog.link(revision.document, "Project", project, revision=revision.name, relation="Evidence")
        references = {row["id"]: row for row in catalog.detail(revision.document)["references"]}
        self.assertTrue(references[ordinary]["can_remove"])
        self.assertFalse(references[evidence]["can_remove"])

        frappe.set_user(READER)
        self.assertFalse(any(row["can_remove"] for row in catalog.detail(revision.document)["references"]))
        with self.assertRaises(frappe.PermissionError):
            catalog.unlink(revision.document, ordinary)
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.PermissionError):
            catalog.unlink(other.document, ordinary)
        with self.assertRaises(frappe.PermissionError):
            catalog.unlink(revision.document, evidence)

        catalog.unlink(revision.document, ordinary)
        detail = catalog.detail(revision.document)
        self.assertEqual([row["id"] for row in detail["references"]], [evidence])
        self.assertEqual(detail["primary_context"], {"doctype": "Project", "name": project})
        self.assertEqual(detail["effective"]["name"], revision.name)

    def test_document_id_selects_the_visible_revision_with_the_current_filters(self):
        tag = self.make_tag()
        first = self.make_document()
        other = self.make_document(document_number=first.document)
        console.update_tags(other.document, add=[tag])
        draft = ingest(
            document=first.document, title="Working copy", filename="draft.txt", content=b"Draft text",
            operation_id=frappe.generate_hash(length=20),
        )
        query = {"query": first.document.lower()}
        with patch("dinext_dms.semantic.ranked_documents", return_value=[]) as model:
            for search in (console.list_documents, console.semantic_documents):
                result = search(query)
                self.assertEqual([(r["document"], r["name"]) for r in result["items"]], [(first.document, first.name)])
                self.assertIsNone(result["next"])
                self.assertEqual(search({**query, "tags": [tag]})["items"], [])
            model.assert_not_called()
        working = console.list_documents({**query, "scope": "working", "sort_by": "title_asc"})
        self.assertEqual([r["name"] for r in working["items"]], [draft.name])
        frappe.set_user(READER)
        self.assertEqual(console.list_documents({**query, "scope": "working"})["items"], [])
        self.assertEqual(console.list_documents({**query, "my_approvals": True})["items"], [])

    def test_exact_revision_search_uses_its_own_history_files_and_filters(self):
        tag, other_tag = self.make_tag(), self.make_tag()
        first = self.make_document()
        console.update_tags(first.document, add=[tag])
        second = ingest(
            document=first.document, title="Second edition", filename="second.txt", content=b"Second",
            operation_id=frappe.generate_hash(length=20),
        )
        register_archive(second.name, frappe.generate_hash(length=20))
        draft = ingest(
            document=first.document, title="Third edition", filename="third.txt", content=b"Third",
            operation_id=frappe.generate_hash(length=20),
        )
        filters = {"query": first.name.upper(), "tags": [tag], "sort_by": "title_asc"}
        frappe.set_user(READER)
        with patch("dinext_dms.semantic.ranked_documents", return_value=[]) as model:
            for search in (console.list_documents, console.semantic_documents):
                with self.subTest(search=search.__name__):
                    page = search(filters)
                    self.assertEqual([(r["document"], r["name"], r["filename"]) for r in page["items"]],
                                     [(first.document, first.name, "console.txt")])
                    self.assertIsNone(page["next"])
                    self.assertEqual(search({**filters, "tags": [other_tag]})["items"], [])
            model.assert_not_called()
            for search in (console.list_documents, console.semantic_documents):
                self.assertEqual(search({**filters, "query": draft.name})["items"], [])
        self.assertEqual(console.list_documents(filters, start=1)["items"], [])
        self.assertEqual(console.list_documents({**filters, "scope": "working"})["items"], [])
        self.assertEqual(console.list_documents({**filters, "my_approvals": True})["items"], [])
        frappe.set_user(AUTHOR)
        for scope in ("effective", "working"):
            page = console.list_documents({**filters, "scope": scope, "query": draft.name})
            self.assertEqual([(row["name"], row["filename"]) for row in page["items"]], [(draft.name, "third.txt")])

    def test_words_and_registration_numbers_that_resemble_revision_ids_still_work(self):
        tag = self.make_tag()
        revision = self.make_document(document_number="abc0123456")
        console.update_tags(revision.document, add=[tag])
        filters = {"query": revision.document_number, "tags": [tag]}
        self.assertEqual([r["name"] for r in console.list_documents(filters)["items"]], [revision.name])
        from dinext_dms import semantic
        from dinext_dms.rag_config import EmbeddingConfig

        config = EmbeddingConfig(document_model="document", query_model="query")
        with (
            patch.object(semantic, "configured", return_value=True),
            patch.object(semantic, "get_config", return_value=config),
            patch.object(semantic, "ranked_documents", return_value=[]) as model,
        ):
            self.assertEqual(console.semantic_documents({**filters, "query": "inspection"})["items"], [])
            model.assert_called_once()

    def test_sorted_pages_use_visible_revision_metadata_and_stable_ties(self):
        tag = self.make_tag()
        revisions = [self.make_document() for _ in range(3)]
        for revision, title in zip(revisions, ["Alpha", "Alpha", "Zulu"], strict=True):
            console.update_tags(revision.document, add=[tag])
            ingest(
                title=title, filename="revision.txt", content=title.encode(),
                operation_id=frappe.generate_hash(length=20), document=revision.document,
            )
        ids = sorted(item.document for item in revisions[:2]) + [revisions[2].document]
        selected = {"scope": "working", "sort_by": "title_asc", "tags": [tag]}
        with patch.object(console, "console_page_size", return_value=2):
            first = console.list_documents(selected, cursor="")
            self.assertEqual(first["next"], 2)
            second = console.list_documents(selected, start=first["next"])
            self.assertIsNone(second["next"])
            self.assertEqual([row["document"] for row in first["items"] + second["items"]], ids)
            with patch.object(catalog, "_ordered_candidates", wraps=catalog._ordered_candidates) as scan:
                resumed = console.list_documents(selected, start=first["next"], cursor=first["next_cursor"])
            self.assertEqual(resumed, second)
            self.assertGreater(scan.call_args_list[0].args[3], 0)
            self.assertEqual(console.list_documents(selected, start=first["next"], cursor="obsolete")["items"],
                             second["items"])
            frappe.set_user(READER)
            self.assertEqual(console.list_documents(selected, start=first["next"], cursor=first["next_cursor"])["items"], [])
            self.assertEqual(console.list_documents(selected)["items"], [])

    def test_pinned_and_assigned_revisions_sort_by_their_own_metadata_across_pages(self):
        project = seed_attachment_project("DMS pinned sort " + frappe.generate_hash(length=10))
        revisions = []
        for title, number in [("Zulu", "A"), ("Alpha", "Z")]:
            frappe.set_user(AUTHOR)
            pinned = ingest(
                title=title, document_number=number, filename="pinned.txt", content=b"Pinned source",
                operation_id=frappe.generate_hash(length=20), company=COMPANY,
                category=ARCHIVE_CATEGORY, management_mode=c.ARCHIVE,
            )
            register_archive(pinned.name, frappe.generate_hash(length=20))
            catalog.link(pinned.document, "Project", project, revision=pinned.name, relation="Evidence")
            revisions.append(pinned)
        # The first document has a different working title. The second has no working pointer.
        ingest(document=revisions[0].document, title="A different draft", document_number="ZZ",
               filename="draft.txt", content=b"Draft", operation_id=frappe.generate_hash(length=20))
        assigned = {item.name for item in revisions}
        with patch.object(catalog, "_personal_approval_revisions", return_value=assigned):
            for context in [{"scope": "related", "target_doctype": "Project", "target_name": project},
                            {"my_approvals": True}]:
                for sort_by, expected in [("title_asc", list(reversed(revisions))), ("document_code_asc", revisions)]:
                    first = catalog.list_documents(**context, sort_by=sort_by, page_size=1)
                    self.assertEqual([item["name"] for item in first["items"]], [expected[0].name])
                    self.assertEqual(first["next"], 1)
                    second = catalog.list_documents(**context, sort_by=sort_by, start=first["next"], page_size=1)
                    self.assertEqual([item["name"] for item in second["items"]], [expected[1].name])
                    self.assertIsNone(second["next"])

    def test_quick_edit_creates_one_working_revision_and_preserves_the_sealed_original(self):
        effective = self.make_document()
        original_title, original_hash = effective.title, effective.content_fingerprint
        args = dict(document=effective.document, revision=effective.name, title="Revised title",
                    document_number="UP-42", expiry_date="2032-04-15", operation_id=frappe.generate_hash(length=20))
        first = console.quick_edit(**args)
        self.assertEqual(console.quick_edit(**args), first)
        self.assertNotEqual(first["revision"], effective.name)
        effective.reload()
        self.assertEqual((effective.title, effective.content_fingerprint), (original_title, original_hash))
        detail = console.get_document(effective.document)
        self.assertEqual(detail["effective"]["name"], effective.name)
        self.assertEqual(detail["working"]["document_number"], "UP-42")
        self.assertEqual(str(detail["expiry_date"]), "2032-04-15")
        with self.assertRaises(frappe.ValidationError):
            console.quick_edit(**{**args, "title": "Other title", "operation_id": frappe.generate_hash(length=20)})
        console.quick_edit(effective.document, first["revision"], review_date="2032-03-15")
        self.assertEqual(str(console.get_document(effective.document)["expiry_date"]), "2032-04-15")
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            console.quick_edit(effective.document, effective.name, expiry_date="")

    def test_tags_match_any_and_mutation_requires_edit_access(self):
        first_tag, second_tag = self.make_tag(), self.make_tag()
        both, first, second = self.make_document(), self.make_document(), self.make_document()
        console.update_tags(both.document, add=[first_tag, second_tag])
        console.update_tags(first.document, add=[first_tag])
        console.update_tags(second.document, add=[second_tag])
        frappe.set_user(READER)
        selected = {"tags": [first_tag, second_tag]}
        matched = {row["document"]: row for row in console.list_documents(selected)["items"]}
        self.assertEqual(set(matched), {both.document, first.document, second.document})
        self.assertEqual(matched[both.document]["filename"], "console.txt")
        self.assertTrue(matched[both.document]["document_date"])
        self.assertCountEqual([row["name"] for row in matched[both.document]["tags"]], [first_tag, second_tag])
        with self.assertRaises(frappe.PermissionError):
            console.update_tags(both.document, remove=[second_tag])
        frappe.set_user(AUTHOR)
        console.update_tags(both.document, remove=[second_tag])
        self.assertEqual(console.get_document(both.document)["effective"]["name"], both.name)
        self.assertEqual(
            {row["document"] for row in console.list_documents(selected)["items"]},
            {both.document, first.document, second.document},
        )
        self.assertEqual(
            [row["document"] for row in console.list_documents({"tags": [second_tag]})["items"]],
            [second.document],
        )

    def test_managed_and_standalone_cards_use_the_same_tag_dictionary(self):
        from document_management.frappe_document_management.page.document_management_console import (
            document_management_console as native,
        )

        tag = self.make_tag()
        revision = self.make_document()
        console.update_tags(revision.document, add=[tag])
        frappe.set_user("Administrator")
        standalone = frappe.get_doc({
            "doctype": c.DOCUMENT, "title": "Standalone tag fixture",
        }).insert()
        native.update_document_metadata(standalone.name, tags=[tag])

        self.assertCountEqual(frappe.get_all(
            "Document Tag Link", filters={"tag": tag, "parenttype": "Document", "parentfield": "tags"},
            pluck="parent",
        ), [standalone.name])
        self.assertTrue(frappe.db.exists(c.REVISION_TAG, {"revision": revision.name, "tag": tag, "manual_tag": 1}))

        frappe.set_user(READER)
        self.assertEqual(
            [row["document"] for row in console.list_documents({"tags": [tag]})["items"]],
            [revision.document],
        )
        self.assertEqual([row.name for row in native.get_documents(tags=[tag])], [standalone.name])

        frappe.set_user(AUTHOR)
        console.update_tags(revision.document, remove=[tag])
        self.assertFalse(frappe.db.exists(c.REVISION_TAG, {"revision": revision.name, "tag": tag}))
        self.assertEqual(console.get_document(revision.document)["effective"]["name"], revision.name)
        self.assertEqual([row.tag for row in frappe.get_doc(c.DOCUMENT, standalone.name).tags], [tag])

    def test_draft_tags_only_match_the_readable_draft(self):
        from frappe import client

        tag = self.make_tag()
        effective = self.make_document()
        working = ingest(title="Draft with its own tags", filename="draft.txt", content=b"Revised content",
                         document=effective.document, operation_id=frappe.generate_hash(length=20))
        console.update_tags(effective.document, revision=working.name, add=[tag])
        self.assertEqual(console.open_document(effective.document, revision=effective.name)["tags"], [])
        self.assertEqual([row.name for row in console.open_document(effective.document, revision=working.name)["tags"]], [tag])
        self.assertEqual([row.name for row in console.get_revision_fields(effective.document, working.name)["tags"]], [tag])
        self.assertEqual([row["name"] for row in console.list_documents({"tags": [tag], "scope": "working"})["items"]],
                         [working.name])
        other = self.make_document()
        with self.assertRaises(frappe.PermissionError):
            console.update_tags(other.document, revision=working.name, remove=[tag])
        frappe.db.set_value(c.REVISION, effective.name, {
            "tagging_checkpoint": "synthetic-checkpoint", "tagging_state": "{}",
        }, update_modified=False)
        frappe.set_user(READER)
        self.assertEqual(console.list_documents({"tags": [tag]})["items"], [])
        self.assertEqual(console.list_documents({"tags": [tag], "scope": "working"})["items"], [])
        raw_revision = client.get(c.REVISION, name=effective.name)
        self.assertEqual(raw_revision["name"], effective.name)
        self.assertIsNone(raw_revision.get("tagging_checkpoint"))
        self.assertIsNone(raw_revision.get("tagging_state"))
        with self.assertRaises(frappe.DoesNotExistError):
            console.open_document(effective.document, revision=working.name)

    def test_managed_tag_links_are_protected_from_direct_api_access(self):
        from document_management.frappe_document_management.utils.document_provider import provider_write
        from frappe import client

        from dinext_dms import document_desk, link_permissions

        tag = self.make_tag()
        replacement = self.make_tag()
        revision = self.make_document()
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        managed_link = parent.append("tags", {"tag": tag})
        with provider_write(c.PROVIDER):
            parent.save(ignore_permissions=True)

        frappe.set_user("Administrator")
        standalone = frappe.get_doc({
            "doctype": c.DOCUMENT, "title": "Standalone tag access fixture", "tags": [{"tag": tag}],
        }).insert()
        ordinary_link, = standalone.tags
        frappe.set_user(READER)
        self.assertEqual(
            [row.name for row in client.get_list("Document Tag Link", filters={"tag": tag}, parent="Document")],
            [ordinary_link.name],
        )
        self.assertEqual(
            document_desk.client_get("Document Tag Link", ordinary_link.name, parent="Document")["tag"], tag,
        )
        for read in (
            lambda: document_desk.client_get("Document Tag Link", managed_link.name, parent="Document"),
            lambda: document_desk.client_get("Document Tag Link", filters={"name": managed_link.name},
                                             parent="Document"),
            lambda: link_permissions.get_link_title("Document Tag Link", managed_link.name),
        ):
            with self.assertRaises((frappe.PermissionError, frappe.DoesNotExistError)):
                read()

        frappe.set_user("Administrator")
        with self.assertRaises(frappe.PermissionError):
            frappe.share.add("Document Tag Link", managed_link.name, user=READER)
        row = frappe.get_doc("Document Tag Link", managed_link.name)
        row.tag = replacement
        with self.assertRaises(frappe.PermissionError):
            row.save()
        with self.assertRaises(frappe.PermissionError):
            standalone.append("tags", {"name": managed_link.name, "tag": tag})
            standalone.save()
        self.assertEqual(frappe.db.get_value("Document Tag Link", managed_link.name, ["parent", "tag"]),
                         (revision.document, tag))

    def test_filter_management_follows_create_and_record_permissions(self):
        shared = self.make_tag()
        other = self.make_tag()

        def editable(settings, key, name):
            return next(row.get("can_edit", False) for row in settings[key] if row["name"] == name)

        settings = console.options()
        self.assertTrue(settings["can_create_categories"])
        self.assertTrue(settings["can_create_tags"])
        self.assertTrue(editable(settings, "categories", ARCHIVE_CATEGORY))
        self.assertTrue(editable(settings, "tags", shared))

        frappe.set_user(READER)
        settings = console.options()
        self.assertFalse(settings["can_create_categories"])
        self.assertFalse(settings["can_create_tags"])
        self.assertFalse(editable(settings, "categories", ARCHIVE_CATEGORY))
        self.assertFalse(editable(settings, "tags", shared))

        frappe.set_user("Administrator")
        frappe.share.add(console.TAG, shared, user=READER, write=1)
        frappe.set_user(READER)
        self.assertTrue(frappe.has_permission(console.TAG, "write", doc=shared))
        settings = console.options()
        self.assertFalse(settings["can_create_tags"])
        self.assertTrue(editable(settings, "tags", shared))
        self.assertFalse(editable(settings, "tags", other))

    def test_saved_views_are_owner_scoped_and_revalidated(self):
        category = frappe.get_doc(
            {
                "doctype": c.CATEGORY,
                "category_name": "DMS View " + frappe.generate_hash(length=12),
                c.CATEGORY_MODE: c.ARCHIVE,
                "roles_with_access": [{"role": c.READER}],
                "custom_dinext_full_roles": [{"role": c.READER}],
            }
        ).insert()
        self.make_document(category=category.name)
        frappe.set_user(READER)
        filters = {"categories": [category.name], "scope": "archive", "company": COMPANY, "view_mode": "list"}
        view_name = "DMS console view " + frappe.generate_hash(length=12)
        first = console.save_saved_view(view_name, filters)
        saved = console.save_saved_view(view_name, {**filters, "query": "DMS console", "sidebar_width": 0.62})
        self.assertEqual(saved["name"], first["name"])
        self.assertNotIn("sidebar_width", first["filters"])
        self.assertEqual(saved["filters"]["sidebar_width"], 0.62)

        def matching_views():
            return [row for row in console.list_saved_views() if row["view_name"] == view_name]

        self.assertEqual(matching_views(), [saved])
        frappe.set_user(AUTHOR)
        self.assertEqual(matching_views(), [])
        with self.assertRaises(frappe.DoesNotExistError):
            console.delete_saved_view(saved["name"])

        frappe.set_user("Administrator")
        category.set("roles_with_access", [{"role": c.EDITOR}])
        category.set("custom_dinext_full_roles", [{"role": c.EDITOR}])
        category.save()
        frappe.set_user(READER)
        self.assertIsNone(matching_views()[0]["filters"])
        self.assertEqual(
            console.list_documents(saved["filters"]),
            {"items": [], "next": None, "unavailable": True, "page_size": console.console_page_size()},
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
        self.assertEqual(console.list_documents({"query": revision.document})["items"], [])
        self.assertEqual(console.list_documents({"query": revision.name})["items"], [])
        with self.assertRaises((frappe.DoesNotExistError, frappe.PermissionError)):
            console.get_document(revision.document)

        frappe.set_user("Administrator")
        missing_project = "missing-" + frappe.generate_hash(length=14)
        frappe.db.set_value(c.DOCUMENT, revision.document, c.TARGET_NAME, missing_project)
        with self.assertRaises(frappe.DoesNotExistError):
            console.get_document(revision.document)
        self.assertNotIn(missing_project, str(frappe.local.message_log))

class TestConsoleFilterDefaults(TestCase):
    def test_legacy_company_single_record_and_error_scope_are_restored(self):
        filters = console._filters({
            "company": "DMS Example", "target_doctype": "Project", "target_name": "DMS Project",
            "scope": "processing_errors",
        })
        self.assertEqual(filters["scope"], "effective")
        self.assertTrue(filters["processing_errors"])
        self.assertEqual(filters["related_records"], [
            {"doctype": "Company", "name": "DMS Example"},
            {"doctype": "Project", "name": "DMS Project"},
        ])

    def test_older_saved_views_keep_default_sort_and_new_views_keep_their_sort(self):
        self.assertEqual(console._filters({"view_mode": "list"}).get("sort_by"), "modified_desc")
        self.assertEqual(console._filters({"sort_by": "title_asc"}).get("sort_by"), "title_asc")

    def test_sidebar_width_is_an_optional_viewport_ratio(self):
        for width in (0.3, 0.537, 0.7):
            with self.subTest(width=width):
                self.assertEqual(console._filters({"sidebar_width": width})["sidebar_width"], width)
        for width in (None, True, "0.5", 0.29, 0.71, float("inf"), float("nan")):
            with self.subTest(width=width):
                self.assertNotIn("sidebar_width", console._filters({"sidebar_width": width}))


class TestSidebarWorkflowActions(TestCase):
    def test_unrelated_workflow_field_cannot_mark_a_revision_as_assigned(self):
        route = frappe._dict(document_type=c.REVISION, workflow_state_field="custom_audit_state", states=[])
        transition = {"workflow": "Independent audit", "action": "Inspect", "next_state": "Filed"}
        with patch.object(frappe, "get_cached_doc", return_value=route):
            self.assertFalse(catalog.can_take_sidebar_action(transition, {c.APPROVER}))

    def test_configured_withdrawal_is_an_editor_sidebar_action(self):
        transition = {"action": "Recall for correction", "next_state": c.WITHDRAWN}
        self.assertTrue(catalog.can_take_sidebar_action(transition, {c.EDITOR}, include_editor_actions=True))
        self.assertFalse(catalog.can_take_sidebar_action(transition, {c.APPROVER}, include_editor_actions=True))
        self.assertFalse(catalog.can_take_sidebar_action(transition, {c.EDITOR}))
