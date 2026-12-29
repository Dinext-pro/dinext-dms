from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import frappe
from frappe.model.rename_doc import rename_doc
from frappe.tests.utils import FrappeTestCase

from dinext_dms import console, constants as c
from dinext_dms.document_fields import CURRENT_REVISION, FIELD_RULES, FIELD_VERSION_RULES, NEW_REVISION
from dinext_dms.file_markers import IS_DMS
from dinext_dms.folders import FolderTree, get_folder_options, manage_folder, readable_folder, validate_assignment
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import backfill_revision_folders, register_archive, revision_fields, verify_snapshot
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed


def _native_folder(parent, title, *, private=False, marked=False):
    return frappe.get_doc({
        "doctype": "File", "is_folder": 1, "file_name": title, "folder": parent,
        "is_private": int(private), IS_DMS: int(marked),
    }).insert()


class TestFolders(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        self.addCleanup(frappe.set_user, "Administrator")
        self.root = manage_folder("create", title="DMS folder " + frappe.generate_hash(length=8))["name"]

    def publish(self, folder):
        revision = ingest(
            filename="location.txt", content=b"Folder history", title="DMS folder history",
            operation_id=frappe.generate_hash(), company=COMPANY, category=ARCHIVE_CATEGORY,
            field_values={"folder": folder},
        )
        register_archive(revision.name, frappe.generate_hash())
        return revision.reload()

    def edit(self, revision, fields):
        card = console.get_revision_fields(revision.document, revision.name)
        reply = console.edit_document(revision.document, revision.name, fields, expected=card["stamp"])
        return frappe.get_doc(c.REVISION, reply["revision"])

    def test_physical_ancestors_and_native_file_rights(self):
        unmarked = _native_folder(self.root, "Transparent")
        leaf = _native_folder(unmarked.name, "Public", marked=True)
        private = _native_folder(unmarked.name, "Private", private=True)
        hidden = _native_folder(private.name, "Public below private", marked=True)
        frappe.set_user(READER)
        frappe.msgprint("Existing notification")
        existing_messages = list(frappe.local.message_log)
        self.assertEqual(existing_messages[-1].message, "Existing notification")
        tree = FolderTree()
        self.assertEqual(tree.display_parent(leaf.name), self.root)
        self.assertEqual(tree.location(unmarked.name), self.root)
        self.assertIsNone(tree.location(hidden.name))
        self.assertNotIn(hidden.name, tree.visible)
        self.assertNotIn("Home", tree.visible)
        self.assertNotIn("Home/Attachments", tree.visible)
        options = get_folder_options("File", self.root, "name", 0, 40, {})
        self.assertEqual({row[0] for row in options}, {self.root, leaf.name})
        self.assertFalse(tree.permissions(leaf.name)["write"])
        self.assertTrue(tree.permissions(leaf.name)["create"])
        self.assertFalse(readable_folder(hidden.name))
        self.assertEqual(frappe.local.message_log, existing_messages)
        for operation, kwargs in (("update", {"folder": leaf.name}), ("create", {"parent": hidden.name})):
            before = list(frappe.local.message_log)
            with self.assertRaises(frappe.PermissionError):
                manage_folder(operation, title="Forbidden", **kwargs)
            self.assertEqual(frappe.local.message_log[:-1], before)
            self.assertEqual(frappe.local.message_log[-1].message, frappe._("Folder is unavailable."))
        owned = manage_folder("create", parent=leaf.name, title="Reader folder")["name"]
        self.assertTrue(FolderTree().permissions(owned)["delete"])
        self.assertIsNone(manage_folder("delete", owned)["name"])

    def test_move_checks_source_and_actual_parents_without_requiring_file_create(self):
        from frappe.core.api.file import move_file
        from frappe.permissions import update_permission_property

        readonly_target = _native_folder(self.root, "Read only", marked=True).name
        frappe.set_user(READER)
        ordinary_parent = _native_folder(self.root, "Writable unmarked parent").name
        source = _native_folder(ordinary_parent, "Movable", marked=True).name
        target = _native_folder(self.root, "Writable target", marked=True).name
        old_parent_denied = _native_folder(self.root, "Old parent denied", marked=True).name
        frappe.set_user("Administrator")
        source_denied = _native_folder(ordinary_parent, "Source denied", marked=True).name
        roles = frappe.get_roles(READER)
        grants = [rule for rule in frappe.get_meta("File", cached=False).permissions
                  if rule.role in roles and rule.create and not rule.permlevel]
        frappe.db.savepoint("dms_folder_move_permissions")

        def restore_permissions():
            frappe.set_user("Administrator")
            # InnoDB may already have rolled back the transaction and its savepoints.
            if any(frappe.db.exists("Custom DocPerm", {"parent": "File", "role": rule.role, "permlevel": 0,
                                                      "if_owner": rule.if_owner or 0, "create": 0}) for rule in grants):
                frappe.db.rollback(save_point="dms_folder_move_permissions")
            frappe.clear_cache(doctype="File")

        self.addCleanup(restore_permissions)
        for rule in grants:
            update_permission_property("File", rule.role, 0, "create", 0, validate=False, if_owner=rule.if_owner or 0)
        frappe.clear_cache(doctype="File")
        frappe.set_user(READER)
        # The change is uncommitted. Load this connection's rules into the request
        # cache even if another site request has already fetched the committed rules.
        meta = frappe.get_meta("File", cached=False)
        self.assertFalse(frappe.has_permission("File", "create"),
                         [(p.role, p.create) for p in meta.permissions if p.role in roles])
        self.assertTrue(frappe.has_permission("File", "write", doc=frappe.get_doc("File", ordinary_parent)))
        tree = FolderTree()
        self.assertEqual(tree.display_parent(source), self.root)
        self.assertTrue(tree.permissions(source)["move"])
        self.assertFalse(tree.permissions(source_denied)["move"])
        self.assertFalse(tree.permissions(old_parent_denied)["move"])
        for folder, destination in ((source_denied, target), (old_parent_denied, target), (source, readonly_target), (source, "")):
            with self.subTest(folder=folder, destination=destination), self.assertRaises(frappe.PermissionError):
                manage_folder("move", folder, parent=destination)
        for action in ("save", "db_set", "spoofed old parent", "direct rename"):
            with self.subTest(action=action), self.assertRaises(frappe.PermissionError):
                doc = frappe.get_doc("File", old_parent_denied)
                if action == "save":
                    doc.folder = target
                    doc.save()
                elif action == "db_set":
                    doc.db_set("folder", target)
                elif action == "spoofed old parent":
                    move_file([{"name": doc.name}], new_parent=target, old_parent=ordinary_parent)
                else:
                    rename_doc("File", doc.name, target + "/" + doc.file_name, force=True, show_alert=False)
            self.assertEqual(frappe.db.get_value("File", old_parent_denied, "folder"), self.root)
        moved = manage_folder("move", source, parent=target)["name"]
        self.assertEqual(moved, target + "/Movable")
        self.assertEqual(frappe.db.get_value("File", moved, "folder"), target)
        self.assertFalse(frappe.db.exists("File", source))

    def test_move_picker_only_suggests_writable_destinations(self):
        from dinext_dms.folder_catalog import FolderBrowser

        readonly = _native_folder(self.root, "Readable destination", marked=True).name
        frappe.set_user(READER)
        parent = _native_folder(self.root, "Writable unmarked parent").name
        source = _native_folder(parent, "Moving folder", marked=True).name
        child = _native_folder(source, "Own child", marked=True).name
        writable = _native_folder(self.root, "Writable destination", marked=True).name
        ordinary = {name for name, _ in get_folder_options("File", self.root, "name", 0, 40, {})}
        self.assertTrue({readonly, source, child, writable}.issubset(ordinary))
        destinations = get_folder_options("File", self.root, "name", 0, 40, {"move_folder": source})
        self.assertEqual({name for name, _ in destinations}, {writable})
        with self.assertRaises(frappe.PermissionError):
            get_folder_options("File", self.root, "name", 0, 40, {"move_folder": writable})
        self.assertFalse(FolderBrowser({"folder": self.root}).metadata()["can_move_to_root"])
        frappe.set_user("Administrator")
        self.assertTrue(FolderBrowser({"folder": self.root}).metadata()["can_move_to_root"])

    def test_inconsistent_file_path_cannot_disclose_a_private_name(self):
        private = _native_folder(self.root, "Private branch", private=True)
        formerly_private = _native_folder(private.name, "Child", marked=True)
        # Simulate an inconsistent pre-existing File whose stored key still names a private ancestor.
        frappe.db.set_value("File", formerly_private.name, "folder", self.root)
        frappe.set_user(READER)
        tree = FolderTree()
        self.assertIsNone(tree.location(formerly_private.name))
        self.assertNotIn(formerly_private.name, tree.visible)
        self.assertFalse(readable_folder(formerly_private.name))
        self.assertNotIn(private.name, str(get_folder_options("File", self.root, "name", 0, 20, {})))
        with self.assertRaises(frappe.PermissionError):
            validate_assignment(formerly_private.name)

    def test_move_checks_cycle_duplicate_and_protected_targets(self):
        branch = manage_folder("create", parent=self.root, title="Branch")["name"]
        child = manage_folder("create", parent=branch, title="Child")["name"]
        with self.assertRaises(frappe.DuplicateEntryError):
            manage_folder("create", parent=self.root, title="Branch")
        with self.assertRaises(frappe.PermissionError):
            manage_folder("move", branch, parent=child)
        for system in ("Home", "Home/Attachments"):
            with self.assertRaises(frappe.PermissionError):
                manage_folder("delete", system)
            with self.assertRaises(frappe.ValidationError):
                frappe.get_doc("File", system).db_set(IS_DMS, 1)
            self.assertFalse(frappe.db.get_value("File", system, IS_DMS))
        with self.assertRaises(frappe.ValidationError):
            manage_folder("create", parent=self.root, title="../bad")
        with self.assertRaises(frappe.ValidationError):
            manage_folder("create", parent=self.root, title="Unmarked", is_dms=0)
        options = get_folder_options("File", self.root, "name", 0, 50, {"move_folder": branch})
        self.assertEqual({name for name, _title in options}, {self.root})
        target = manage_folder("create", parent=self.root, title="Target")["name"]
        outer = {self.root: ("Home/Original", frappe.db.get_value("File", self.root, "creation"))}
        with patch.dict(frappe.flags, {"dms_folder_renames": dict(outer)}):
            with patch("frappe.core.doctype.file.file.setup_folder_path", side_effect=frappe.PermissionError):
                with self.assertRaises(frappe.PermissionError):
                    manage_folder("move", branch, parent=target)
            self.assertEqual(frappe.flags.dms_folder_renames, outer)
            self.assertEqual(frappe.db.get_value("File", branch, "folder"), self.root)
            self.assertEqual(frappe.db.get_value("File", child, "folder"), branch)
            self.assertFalse(frappe.db.exists("File", target + "/Branch"))
        collision = manage_folder("create", parent=target, title="Branch")["name"]
        with self.assertRaises(frappe.ValidationError):
            manage_folder("move", branch, parent=target)
        self.assertEqual(frappe.db.get_value("File", branch, "folder"), self.root)
        self.assertTrue(frappe.db.exists("File", child))
        # Rename and move together when both intermediate names belong to other folders.
        manage_folder("create", parent=self.root, title="Final")
        moved = manage_folder("move", branch, parent=target, title="Final")["name"]
        self.assertTrue(frappe.db.exists("File", collision))
        self.assertEqual(frappe.db.get_value("File", moved + "/Child", "folder"), moved)
        self.assertFalse(frappe.db.exists("File", child))

    def test_hidden_native_contents_trash_and_standalone_prevent_deletion(self):
        folder = manage_folder("create", parent=self.root, title="Protected contents")["name"]
        private = frappe.get_doc({
            "doctype": "File", "folder": folder, "file_name": "private.txt", "is_private": 1,
            "content": frappe.generate_hash().encode(),
        }).insert()
        self.assertFalse(FolderTree().permissions(folder)["delete"])
        with self.assertRaises(frappe.PermissionError):
            validate_assignment(private.name)
        with self.assertRaises(frappe.ValidationError):
            manage_folder("delete", folder)
        private.delete()
        with patch("document_management.frappe_document_management.doctype.document.document.Document.enqueue_processing"):
            standalone = frappe.get_doc({"doctype": c.DOCUMENT, "title": "Folder standalone", "folder": folder}).insert()
        for deleted in (0, 1):
            frappe.db.set_value(c.DOCUMENT, standalone.name, "is_deleted", deleted)
            with self.assertRaises(frappe.ValidationError):
                manage_folder("delete", folder)
        frappe.db.set_value(c.DOCUMENT, standalone.name, "folder", None)
        self.assertIsNone(manage_folder("delete", folder)["name"])

    def test_standalone_and_ordinary_file_manager_keep_unmarked_folders(self):
        ordinary = _native_folder(self.root, "Ordinary")
        with patch("document_management.frappe_document_management.doctype.document.document.Document.enqueue_processing"):
            note = frappe.get_doc({"doctype": c.DOCUMENT, "title": "Native folder selection", "folder": ordinary.name}).insert()
        attachment = frappe.get_doc({
            "doctype": "File", "file_name": "standalone.txt", "folder": ordinary.name, "is_private": 1,
            "content": frappe.generate_hash().encode(),
        }).insert()
        self.assertEqual(note.reload().folder, ordinary.name)
        self.assertFalse(attachment.get(IS_DMS))
        with self.assertRaises(frappe.ValidationError):
            attachment.db_set({"is_folder": 1, IS_DMS: 1, "file_url": None})
        self.assertFalse(frappe.db.get_value("File", attachment.name, "is_folder"))
        destination = _native_folder(self.root, "Standalone target")
        from frappe.core.doctype.file.utils import setup_folder_path

        setup_folder_path(attachment.name, destination.name)
        self.assertEqual(attachment.reload().folder, destination.name)
        self.assertFalse(attachment.get(IS_DMS))

    def set_new_revision_default(self):
        settings = frappe.get_single(c.SETTINGS)
        # Saving a rule replacement deletes the old child rows. Restore their values as new rows.
        previous = [{"fieldname": row.fieldname, "mode": row.mode} for row in settings.get(FIELD_VERSION_RULES)]

        def restore():
            frappe.set_user("Administrator")
            settings.reload()
            settings.set(FIELD_VERSION_RULES, previous)
            settings.save()

        self.addCleanup(restore)
        settings.set(FIELD_VERSION_RULES, [{"fieldname": "*", "mode": NEW_REVISION}])
        settings.save()
        return settings

    def test_new_and_current_folder_rules_and_renamed_immutable_history(self):
        settings = self.set_new_revision_default()
        first_folder = manage_folder("create", parent=self.root, title="First")["name"]
        second_folder = manage_folder("create", parent=self.root, title="Second")["name"]
        first = self.publish(first_folder)
        original_snapshot, checksum = first.metadata_snapshot, first.content_fingerprint
        second = self.edit(first, {"folder": second_folder})
        self.assertNotEqual(first.name, second.name)
        self.assertEqual(second.folder, second_folder)
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, first.document, "folder"), first_folder)
        register_archive(second.name, frappe.generate_hash())
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, first.document, "folder"), second_folder)
        with self.assertRaises(frappe.ValidationError):
            manage_folder("delete", first_folder)
        opened_before_rename = console.get_revision_fields(second.document, second.name)
        # A native File Manager rename updates every child Link, including cancelled histories.
        renamed = self.root + "-renamed"
        rename_doc("File", self.root, renamed, force=True, show_alert=False)
        self.assertEqual(frappe.db.get_value("File", renamed, "file_name"), renamed.rsplit("/", 1)[-1])
        first.reload()
        self.assertEqual(first.folder, renamed + "/First")
        self.assertEqual(revision_fields(first)["folder"], first.folder)
        self.assertEqual((first.metadata_snapshot, first.content_fingerprint), (original_snapshot, checksum))
        verify_snapshot(frappe.get_doc(c.DOCUMENT, first.document), first)
        root_reused = manage_folder("create", title=self.root.split("/")[-1])["name"]
        manage_folder("create", parent=root_reused, title="First")
        with self.assertRaises(frappe.TimestampMismatchError):
            console.edit_document(second.document, second.name, {"folder": first_folder}, expected=opened_before_rename["stamp"])
        self.assertEqual(backfill_revision_folders(apply=True, document=first.document)["updated"], 0)
        self.assertEqual(first.reload().folder, renamed + "/First")
        second.reload()
        second_snapshot = second.metadata_snapshot
        settings.append(FIELD_VERSION_RULES, {"fieldname": "folder", "mode": CURRENT_REVISION})
        settings.save()
        updated = self.edit(second, {"folder": renamed})
        self.assertEqual((updated.name, updated.folder, updated.metadata_snapshot), (second.name, renamed, second_snapshot))
        self.assertEqual(frappe.db.get_value(c.DOCUMENT, first.document, "folder"), renamed)
        with self.assertRaises(frappe.PermissionError):
            updated.db_set("folder", first.folder)
        destination = manage_folder("create", title="DMS history destination " + frappe.generate_hash(length=8))["name"]
        moved = manage_folder("move", renamed, parent=destination)["name"]
        self.assertEqual(first.reload().folder, moved + "/First")
        self.assertEqual((first.metadata_snapshot, first.content_fingerprint), (original_snapshot, checksum))

    def test_required_clear_and_recheck_folder_policy_from_an_open_card(self):
        category = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": "DMS required folder " + frappe.generate_hash(length=8),
            "roles_with_access": [{"role": c.READER}],
            "custom_dinext_full_roles": [{"role": c.READER}],
            FIELD_RULES: [{"fieldname": "folder", "visibility": "Show", "required": 1}],
        }).insert()
        settings = self.set_new_revision_default()
        destination = manage_folder("create", parent=self.root, title="Revoked after opening")["name"]

        def upload(fields):
            return ingest(filename="required.txt", content=b"Folder validation", title="DMS required folder test",
                          operation_id=frappe.generate_hash(), company=COMPANY, category=category.name,
                          field_values=fields)

        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.MandatoryError):
            upload({})
        revision = upload({"folder": self.root})
        register_archive(revision.name, frappe.generate_hash())
        with self.assertRaises(frappe.MandatoryError):
            self.edit(revision, {"folder": None})

        old_card = console.get_revision_fields(revision.document, revision.name)
        frappe.set_user("Administrator")
        category.set(FIELD_RULES, [])
        category.save()
        settings.set(FIELD_VERSION_RULES, [{"fieldname": "*", "mode": CURRENT_REVISION}])
        settings.save()
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.TimestampMismatchError):
            console.edit_document(revision.document, revision.name, {"folder": None}, expected=old_card["stamp"])
        opened = console.get_revision_fields(revision.document, revision.name)
        self.assertIn(destination, {row[0] for row in get_folder_options("File", destination, "name", 0, 10, {})})
        frappe.set_user("Administrator")
        manage_folder("update", destination, is_private=1)
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.PermissionError):
            console.edit_document(revision.document, revision.name, {"folder": destination}, expected=opened["stamp"])
        updated = self.edit(revision, {"folder": None, "review_date": "2035-01-01"})
        self.assertEqual(updated.name, revision.name)
        self.assertFalse(updated.folder)
        self.assertFalse(frappe.db.get_value(c.DOCUMENT, revision.document, "folder"))
        old_location = console.list_documents({"folder_mode": True, "folder": self.root, "query": revision.document})
        self.assertFalse(old_location["items"])
        from dinext_dms import catalog
        from dinext_dms.folder_catalog import FolderBrowser

        root = FolderBrowser({"folder": "", "query": "", "scope": "effective"})
        at_root = catalog.list_documents(physical_folders=root.physical_scope(), query=revision.document)
        self.assertEqual([row["name"] for row in at_root["items"]], [revision.name])

    def test_unmarked_values_are_carried_and_private_paths_are_redacted(self):
        private = manage_folder("create", parent=self.root, title="Private", is_private=1)["name"]
        leaf = manage_folder("create", parent=private, title="Public child")["name"]
        revision = self.publish(leaf)
        frappe.set_user(READER)
        values = console.get_revision_fields(revision.document, revision.name)["values"]
        self.assertIsNone(values.get("folder"))
        self.assertNotIn(private, frappe.as_json(values))
        frappe.set_user("Administrator")
        manage_folder("update", leaf, is_dms=0)
        self.assertEqual(FolderTree().location(leaf), private)
        successor = self.edit(revision, {"description": "<p>Unrelated field</p>"})
        self.assertEqual(successor.folder, leaf)
        file = frappe.get_doc({
            "doctype": "File", "folder": self.root, "file_name": "ordinary.txt", "is_private": 1,
            "content": frappe.generate_hash().encode(),
        }).insert()
        for value in (leaf, file.name, "Home", "Home/Attachments", "Home/missing-test-folder"):
            with self.subTest(value=value), self.assertRaises(frappe.PermissionError):
                ingest(filename="import.txt", content=b"Historical edition", title="Import with invalid folder",
                       operation_id=frappe.generate_hash(), company=COMPANY, category=ARCHIVE_CATEGORY,
                       import_fingerprint="folder-test", field_values={"folder": value})
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.PermissionError):
            validate_assignment(private)


class TestFolderConcurrency(FrappeTestCase):
    def test_assignment_observes_concurrent_unmark_and_duplicate_inserts_are_atomic(self):
        frappe.set_user("Administrator")
        token = "DMS folder race " + frappe.generate_hash(length=10)
        folder = manage_folder("create", title=token)["name"]
        # This class commits only these synthetic File records for its two independent connections.
        frappe.db.commit()
        site, path = frappe.local.site, frappe.local.sites_path

        def concurrent(action, *args):
            frappe.init(site=site, sites_path=path)
            frappe.connect()
            try:
                frappe.set_user("Administrator")
                result = action(*args)
                frappe.db.commit()
                return result
            except BaseException:
                frappe.db.rollback()
                raise
            finally:
                frappe.destroy()

        def assign_from_stale_read(started):
            self.assertEqual(frappe.db.get_value("File", folder, IS_DMS), 1)
            started.set()
            validate_assignment(folder)

        def create_same():
            try:
                return manage_folder("create", parent=folder, title="Same")["name"]
            except frappe.DuplicateEntryError:
                return "duplicate"

        try:
            manage_folder("update", folder, is_dms=0)
            started = Event()
            with ThreadPoolExecutor(max_workers=2) as pool:
                competitor = pool.submit(concurrent, assign_from_stale_read, started)
                try:
                    self.assertTrue(started.wait(12))
                finally:
                    frappe.db.commit()
                with self.assertRaises(frappe.PermissionError):
                    competitor.result(timeout=15)
                frappe.get_doc("File", folder).db_set(IS_DMS, 1)
                frappe.db.commit()
                children = [pool.submit(concurrent, create_same) for _ in range(2)]
                self.assertCountEqual([work.result(timeout=25) for work in children], [folder + "/Same", "duplicate"])
                frappe.delete_doc("File", folder + "/Same")
                manage_folder("delete", folder)

                def insert_during_delete():
                    from document_management.frappe_document_management.utils.document_provider import provider_write

                    self.assertTrue(frappe.db.exists("File", folder))
                    attempted.set()
                    with provider_write(c.PROVIDER):
                        frappe.get_doc({
                            "doctype": c.DOCUMENT, "title": token, "folder": folder, c.OWNER_FIELD: c.PROVIDER,
                        }).insert(ignore_permissions=True)

                attempted = Event()
                assignment = pool.submit(concurrent, insert_during_delete)
                try:
                    self.assertTrue(attempted.wait(20))
                finally:
                    frappe.db.commit()
                with self.assertRaises((frappe.PermissionError, frappe.LinkValidationError)):
                    assignment.result(timeout=30)
                self.assertFalse(frappe.db.exists(c.DOCUMENT, {"title": token}))
        finally:
            frappe.db.rollback()
            child = folder + "/Same"
            if frappe.db.exists("File", child):
                frappe.delete_doc("File", child)
            if frappe.db.exists("File", folder):
                frappe.delete_doc("File", folder)
            frappe.db.commit()
