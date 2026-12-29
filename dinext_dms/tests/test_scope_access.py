import json
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import attachments, catalog, constants as c, folders, scope_access as scope
from dinext_dms.access import document_allowed, revision_allowed
from dinext_dms.file_access import filter_attachment_rows
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import submit_revision
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, employee_gender, seed


def rules(*, view=(), full=()):
    return {"read_roles": list(view), "full_roles": list(full), "read_departments": [], "full_departments": []}


class TestScopedAccess(FrappeTestCase):
    def setUp(self):
        super().setUp()
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        self.folder = folders.manage_folder("create", title="Scope " + frappe.generate_hash(length=10))["name"]

    def tearDown(self):
        frappe.set_user("Administrator")
        super().tearDown()

    def set_access(self, folder, assignments, *, inherit=False):
        current = folders.get_folder_access(folder)
        return folders.manage_folder("update", folder=folder, access=json.dumps({
            "inherit": inherit, "assignments": assignments, "version": current["version"],
        }))

    def new_revision(self, *, folder=None, category=ARCHIVE_CATEGORY):
        seed_id = frappe.generate_hash(length=12)
        return ingest(filename=f"{seed_id}.txt", content=seed_id.encode(), title=seed_id, company=COMPANY,
                      category=category, operation_id=seed_id, field_values={"folder": folder} if folder else {})

    def test_category_view_limits_an_editor_and_new_empty_category_denies(self):
        label = "Scoped " + frappe.generate_hash(length=10)
        category = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": label, "roles_with_access": [{"role": c.READER}],
        }).insert()
        revision = self.new_revision(category=category.name)
        submit_revision(revision.name, frappe.generate_hash(length=12))
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        self.assertTrue(revision_allowed(frappe.get_doc(c.REVISION, revision.name), AUTHOR))
        self.assertFalse(document_allowed(parent, AUTHOR, "edit"))
        frappe.set_user(AUTHOR)
        choices = {item["name"]: item["can_write_documents"] for item in catalog.options()["categories"]}
        self.assertFalse(choices[category.name])
        self.assertTrue(choices[ARCHIVE_CATEGORY])
        self.assertNotIn(category.name, attachments.options()["categories"])
        self.assertIn(ARCHIVE_CATEGORY, attachments.options()["categories"])
        frappe.set_user("Administrator")
        category.set(scope.ROLE_ROWS, [])
        category.save()
        self.assertFalse(document_allowed(parent, AUTHOR))

    def test_scope_of_displayed_revision_and_write_api(self):
        revision = self.new_revision(folder=self.folder)
        parent = frappe.get_doc(c.DOCUMENT, revision.document)
        submit_revision(revision.name, frappe.generate_hash(length=12))
        self.set_access(self.folder, rules(view=(c.READER,)))
        revision.reload()
        self.assertTrue(revision_allowed(revision, AUTHOR, parent=parent))
        self.assertFalse(document_allowed(parent, AUTHOR, "edit", revision=revision))
        from dinext_dms.console import update_tags
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.PermissionError):
            update_tags(parent.name, add=[], remove=[], revision=revision.name)

    def test_trash_actions_require_full_access_to_all_revisions(self):
        from dinext_dms import console, trash

        original = self.new_revision(folder=self.folder)
        submit_revision(original.name, frappe.generate_hash(length=12))
        destination = folders.manage_folder("create", title="New Scope " + frappe.generate_hash(length=10))["name"]
        current = ingest(document=original.document, filename="new-scope.txt", content=b"New scope",
                         title=original.title, operation_id=frappe.generate_hash(length=12),
                         field_values={"folder": destination})
        submit_revision(current.name, frappe.generate_hash(length=12))
        self.set_access(self.folder, rules(view=(c.READER,)))
        frappe.set_user(AUTHOR)
        detail = console.get_document(original.document)
        self.assertTrue(detail["can_edit_tags"])
        self.assertFalse(detail["can_trash"])
        with self.assertRaises(frappe.PermissionError):
            trash.move_to_trash(original.document)
        frappe.set_user("Administrator")
        self.set_access(self.folder, rules(full=(c.EDITOR,)))
        frappe.set_user(AUTHOR)
        trash.move_to_trash(original.document)
        frappe.set_user("Administrator")
        self.set_access(self.folder, rules())
        frappe.set_user(AUTHOR)
        self.assertFalse(any(row["document"] == original.document for row in trash.list_trashed()["items"]))
        with self.assertRaises(frappe.PermissionError):
            trash.restore(original.document)

    def test_folder_overrides_closed_parent_and_hides_path(self):
        frappe.set_user(AUTHOR)
        child = folders.manage_folder("create", parent=self.folder, title="Visible")["name"]
        frappe.set_user("Administrator")
        self.set_access(child, rules(full=(c.READER,)))
        self.set_access(self.folder, rules())
        frappe.set_user(AUTHOR)
        tree = folders.FolderTree()
        self.assertNotIn(self.folder, tree.visible)
        self.assertIn(child, tree.visible)
        self.assertEqual(tree.display_parent(child), "")
        alias = tree.safe_reference(child)
        self.assertTrue(alias)
        self.assertNotIn(self.folder, alias)
        self.assertEqual(folders.folder_identity(alias), child)
        settings = folders.get_folder_access(alias)
        self.assertIsNone(settings["source_label"])
        self.assertEqual(settings["inherited"], rules())

    def test_category_subject_lookup_requires_category_write_or_create(self):
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            scope.get_category_access_subjects("Role", c.EDITOR, ARCHIVE_CATEGORY)
        with self.assertRaises(frappe.PermissionError):
            scope.get_category_access_subjects("Department")
        frappe.set_user("Administrator")
        for category in ("", ARCHIVE_CATEGORY):
            self.assertEqual(scope.get_category_access_subjects("Role", c.EDITOR, category),
                             [{"value": c.EDITOR, "description": ""}])
        with self.assertRaises(frappe.PermissionError):
            scope.get_category_access_subjects("Employee", category=ARCHIVE_CATEGORY)

    def test_folder_inheritance_changes_on_next_read(self):
        child = folders.manage_folder("create", parent=self.folder, title="Child")["name"]
        self.set_access(self.folder, rules(view=(c.READER,)))
        self.assertEqual(scope.folder_level(child, AUTHOR), scope.Access.READ)
        frappe.set_user(AUTHOR)
        self.assertIn(child, [name for name, _ in folders.get_folder_options("File", child, "name", 0, 10)])
        self.assertEqual(folders.get_folder_options("File", child, "name", 0, 10, {"writable_only": 1}), [])
        frappe.set_user("Administrator")
        self.set_access(child, rules(full=(c.READER,)))
        self.assertEqual(scope.folder_level(child, AUTHOR), scope.Access.FULL)
        preview = folders.get_folder_access(child)
        self.assertFalse(preview["inherit"])
        self.assertEqual(preview["inherited"], rules(view=(c.READER,)))
        self.assertEqual(preview["source_label"], frappe.db.get_value("File", self.folder, "file_name"))
        self.set_access(child, rules(), inherit=True)
        self.assertEqual(scope.folder_level(child, AUTHOR), scope.Access.READ)

    def test_category_and_folder_use_only_active_direct_departments(self):
        token = frappe.generate_hash(length=10)
        parent = frappe.get_doc(doctype="Department", department_name=f"DMS Parent {token}",
                                company=COMPANY, is_group=1).insert()
        department = frappe.get_doc(doctype="Department", department_name=f"DMS Child {token}",
                                    company=COMPANY, parent_department=parent.name).insert()
        user = frappe.get_doc(doctype="User", email=f"dms-scope-{token}@example.test",
                              first_name="DMS Scope", send_welcome_email=0, user_type="System User").insert()
        employee = frappe.get_doc(
            doctype="Employee", first_name=f"DMS Scope {token}", company=COMPANY, department=department.name,
            gender=employee_gender(), date_of_birth="1990-01-01", date_of_joining="2025-01-01",
            status="Active", user_id=user.name, create_user_permission=0,
        ).insert()
        category = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": f"DMS Scope {token}",
            scope.DEPARTMENT_ROWS: [{"department": department.name}],
            scope.FULL_DEPARTMENTS: [{"department": department.name}],
        }).insert()

        self.set_access(self.folder, {**rules(), "read_departments": [parent.name]})
        self.assertEqual(scope.category_level(category.name, user.name), scope.Access.FULL)
        self.assertEqual(scope.scope_level(category.name, self.folder, user.name), scope.Access.DENY)
        self.set_access(self.folder, {**rules(), "read_departments": [department.name]})
        self.assertEqual(scope.scope_level(category.name, self.folder, user.name), scope.Access.READ)
        frappe.db.set_value("Employee", employee.name, "status", "Inactive")
        self.assertEqual(scope.category_level(category.name, user.name), scope.Access.DENY)
        self.assertEqual(scope.folder_level(self.folder, user.name), scope.Access.DENY)

    def test_internal_record_unavailable_even_to_administrator(self):
        row = scope.settings_row(self.folder)
        self.assertFalse(row.has_permission("read"))
        self.assertFalse(row.has_permission("write"))
        self.assertEqual(frappe.get_list(scope.FOLDER_ACCESS, filters={"name": row.name}, pluck="name"), [])
        with self.assertRaises(frappe.PermissionError):
            row.db_set("inherit", 0)
        with self.assertRaises(frappe.PermissionError):
            row.delete(ignore_permissions=True)
        with self.assertRaises(frappe.PermissionError):
            frappe.get_doc({
                "doctype": "DocShare", "share_doctype": scope.FOLDER_ACCESS, "share_name": row.name,
                "user": AUTHOR, "read": 1,
            }).insert(ignore_permissions=True)
        self.assertTrue(scope.settings_row(self.folder).inherit)

    def test_recreated_folder_does_not_inherit_deleted_settings(self):
        path = self.folder
        title = frappe.db.get_value("File", path, "file_name")
        self.set_access(path, rules(view=(c.READER,)))
        old = scope.settings_row(path).name
        folders.manage_folder("delete", folder=path)
        self.assertFalse(frappe.db.exists(scope.FOLDER_ACCESS, old))
        self.assertEqual(folders.manage_folder("create", title=title)["name"], path)
        self.assertNotEqual(scope.settings_row(path).name, old)
        self.assertTrue(folders.get_folder_access(path)["inherit"])

    def test_internal_flag_is_cleared_on_a_failed_write(self):
        with self.assertRaises(RuntimeError):
            with scope._internal_write(self.folder):
                self.assertTrue(scope.internal_write_allowed(self.folder))
                raise RuntimeError("synthetic failure")
        self.assertFalse(scope.internal_write_allowed(self.folder))

    def test_viewer_cannot_read_or_save_folder_settings(self):
        state = folders.get_folder_access(self.folder)
        self.set_access(self.folder, rules(view=(c.READER,)))
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            folders.get_folder_access(self.folder)
        with self.assertRaises(frappe.PermissionError):
            folders.manage_folder("update", folder=self.folder, access=json.dumps({
                "inherit": False, "version": state["version"], "assignments": rules(full=(c.READER,)),
            }))

    def test_stale_configuration_keeps_folder_name_and_settings(self):
        original = folders.get_folder_access(self.folder)["version"]
        self.set_access(self.folder, rules(view=(c.READER,)))
        row = scope.settings_row(self.folder)
        with patch.object(folders, "rename_doc") as rename:
            with self.assertRaises(scope.FolderAccessConflict) as conflict:
                folders.manage_folder("update", folder=self.folder, title="Stale rename", access=json.dumps({
                    "inherit": False, "version": original, "assignments": rules(full=(c.READER,)),
                }))
            rename.assert_not_called()
        self.assertEqual(conflict.exception.http_status_code, 409)
        self.assertEqual(scope.settings_row(self.folder).name, row.name)
        self.assertEqual(folders.get_folder_access(self.folder)["assignments"], rules(view=(c.READER,)))

    def test_invalid_assignments_rejected_without_leaking_internal_context(self):
        with self.assertRaises(frappe.ValidationError):
            self.set_access(self.folder, rules(view=(c.READER,), full=(c.READER,)))
        with patch.object(scope, "_internal_write", wraps=scope._internal_write):
            self.set_access(self.folder, rules(view=(c.READER,)))
        self.assertFalse(scope.internal_write_allowed(self.folder))
        row = scope.settings_row(self.folder)
        self.assertEqual(json.loads(row.assignments), rules(view=(c.READER,)))

    def test_scope_list_drops_closed_file_and_keeps_independent_file(self):
        from frappe.utils.file_manager import save_file

        revision = self.new_revision(folder=self.folder)
        submit_revision(revision.name, frappe.generate_hash(length=12))
        name = frappe.generate_hash(length=12)
        secured = save_file(f"managed-{name}.txt", name.encode(), c.REVISION, revision.name, is_private=1)
        ordinary = save_file(f"ordinary-{name}.txt", f"ordinary {name}".encode(), None, None, is_private=1)
        self.set_access(self.folder, rules(view=(c.READER,)))
        frappe.set_user(AUTHOR)
        self.assertTrue(frappe.get_doc("File", secured.name).is_downloadable())
        frappe.set_user("Administrator")
        self.set_access(self.folder, rules())
        frappe.set_user(AUTHOR)
        self.assertFalse(frappe.get_doc("File", secured.name).has_permission("read"))
        self.assertFalse(frappe.get_doc("File", secured.name).is_downloadable())
        visible = filter_attachment_rows([{"name": secured.name}, {"name": ordinary.name}])
        self.assertEqual(visible, [{"name": ordinary.name}])
        self.assertEqual(frappe.get_list("File", filters={"name": secured.name}, pluck="name"), [])
        frappe.set_user("Administrator")
        with self.assertRaises(frappe.PermissionError):
            frappe.get_doc({"doctype": "DocShare", "share_doctype": "File", "share_name": secured.name,
                            "user": AUTHOR, "read": 1}).insert(ignore_permissions=True)

    def test_category_and_file_guards_agree_on_a_standalone_document(self):
        name = "Native scope " + frappe.generate_hash(length=12)
        category = frappe.get_doc({"doctype": c.CATEGORY, "category_name": name}).insert()
        document = frappe.get_doc({"doctype": c.DOCUMENT, "title": name, "category": category.name}).insert()
        from dinext_dms.file_access import guard_standard_document
        self.assertIs(guard_standard_document(document, "read", AUTHOR), False)
        self.assertIs(guard_standard_document(document, "write", AUTHOR), False)
        category.set(scope.ROLE_ROWS, [{"role": c.READER}])
        category.save()
        self.assertIsNone(guard_standard_document(document, "read", AUTHOR))
        self.assertIs(guard_standard_document(document, "write", AUTHOR), False)

    def test_category_migration_can_run_again_after_a_customer_sets_read_only(self):
        from dinext_dms.patches import apply_scope_access

        token = frappe.generate_hash(length=10)
        legacy_open = frappe.get_doc(doctype=c.CATEGORY, category_name=f"DMS Legacy Open {token}").insert()
        legacy_assigned = frappe.get_doc({
            "doctype": c.CATEGORY, "category_name": f"DMS Legacy Assigned {token}",
            scope.ROLE_ROWS: [{"role": c.READER}],
        }).insert()
        legacy = [legacy_open.name, legacy_assigned.name]
        for name in legacy:
            frappe.db.set_value(c.CATEGORY, name, "custom_dinext_access_initialized", 0)
        get_all = frappe.get_all

        def fixture_rows(doctype, *args, **kwargs):
            if doctype == c.CATEGORY and "custom_dinext_access_initialized" in (kwargs.get("filters") or {}):
                kwargs["filters"] = {**kwargs["filters"], "name": ("in", legacy)}
            elif doctype == "File" and kwargs.get("filters") == {"is_folder": 1, scope.IS_DMS: 1}:
                kwargs["filters"] = {**kwargs["filters"], "name": self.folder}
            return get_all(doctype, *args, **kwargs)

        with (
            patch.object(apply_scope_access, "create_custom_fields"),
            patch.object(apply_scope_access, "configure_file_marker"),
            patch.object(apply_scope_access, "_originals", return_value=[]),
            patch.object(frappe, "get_all", side_effect=fixture_rows),
        ):
            report = apply_scope_access.preflight()
            self.assertEqual(report["legacy_categories"], 2)
            self.assertEqual(report["open_categories"], [legacy_open.name])
            apply_scope_access.execute()
            self.assertEqual(scope.category_level(legacy_open.name, AUTHOR), scope.Access.FULL)
            self.assertEqual(scope.category_level(legacy_assigned.name, AUTHOR), scope.Access.FULL)
            legacy_assigned.reload()
            legacy_assigned.set(scope.FULL_ROLES, [])
            legacy_assigned.save()
            apply_scope_access.execute()
            self.assertEqual(apply_scope_access.preflight()["legacy_categories"], 0)
            self.assertEqual(scope.category_level(legacy_assigned.name, AUTHOR), scope.Access.READ)
