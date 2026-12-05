from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from dinext_dms import api, constants as c, link_rules
from dinext_dms.access import check_target
from dinext_dms.ingestion import ingest
from dinext_dms.link_permissions import search_link
from dinext_dms.target_picker import search_records, search_types
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed


class TestLinkRules(FrappeTestCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(frappe.set_user, "Administrator")
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        self.settings = frappe.get_doc(c.SETTINGS)
        self.settings.set(c.LINK_DOCTYPES, [])
        get_cached_doc = frappe.get_cached_doc

        def cached(doctype, *args, **kwargs):
            return self.settings if doctype == c.SETTINGS else get_cached_doc(doctype, *args, **kwargs)

        self.enterContext(patch.object(frappe, "get_cached_doc", side_effect=cached))
        self.target = frappe.get_doc({
            "doctype": "Note", "title": "Synthetic DMS link " + frappe.generate_hash(length=10),
            "content": "Synthetic record", "public": 0,
        }).insert()
        for user in (AUTHOR, READER):
            frappe.share.add("Note", self.target.name, user, read=1)

    def _ingest(self, **context):
        with patch("frappe.enqueue"):
            return ingest(
                title="Synthetic DMS reference", operation_id=frappe.generate_hash(length=24),
                filename="reference.txt", content=b"Synthetic attachment", company=COMPANY,
                category=ARCHIVE_CATEGORY, management_mode=c.ARCHIVE, **context,
            )

    def test_new_target_type_uses_frappe_access(self):
        self.assertIsNotNone(check_target("Note", self.target.name, user="Administrator"))
        self.assertIsNotNone(check_target("Note", self.target.name, user=AUTHOR))
        self.assertIsNone(check_target("Note", self.target.name, user=AUTHOR, permission="write"))
        self.assertIsNone(check_target("Note", self.target.name, user=AUTHOR, creation="2000-01-01"))

    def test_editor_can_bind_read_only_record_without_resaving_it(self):
        modified = frappe.db.get_value("Note", self.target.name, "modified")
        frappe.set_user(AUTHOR)
        revision = self._ingest(primary_doctype="Note", primary_name=self.target.name)
        reference = api.link(revision.document, "Note", self.target.name, revision=revision.name)
        self.assertTrue(frappe.db.exists(c.REFERENCE, reference["name"]))
        self.assertEqual(frappe.db.get_value("Note", self.target.name, "modified"), modified)

    def test_rules_prefer_type_then_general_then_read_default(self):
        settings = frappe.get_doc(c.SETTINGS)
        self.assertIsNone(link_rules.rule_for("Note"))
        general = settings.append(c.LINK_RULES, {"required_permission": "Write"})
        exact = settings.append(c.LINK_RULES, {"target_doctype": "Note", "required_permission": "Read"})
        with patch("dinext_dms.link_rules.frappe.get_cached_doc", return_value=settings):
            self.assertIs(link_rules.rule_for("Note"), exact)
            self.assertIs(link_rules.rule_for("Task"), general)
        link_rules.validate_settings(settings)
        settings.append(c.LINK_RULES, {"target_doctype": "Note", "required_permission": "Write"})
        with self.assertRaises(frappe.ValidationError):
            link_rules.validate_settings(settings)

    def test_rules_only_apply_to_new_links_and_current_read_access_still_applies(self):
        frappe.set_user(AUTHOR)
        revision = self._ingest(primary_doctype="Note", primary_name=self.target.name)
        existing = api.link(revision.document, "Note", self.target.name, revision=revision.name)
        frappe.set_user("Administrator")
        frappe.db.set_value("Note", self.target.name, "docstatus", 1)
        frappe.set_user(AUTHOR)
        rule = frappe._dict(required_permission="Write", block_if_submitted=1)
        with patch.object(link_rules, "rule_for", return_value=rule):
            self.assertEqual(api.link(revision.document, "Note", self.target.name, revision=revision.name), existing)
            self.assertTrue(api.get_document(revision.document)["references"])
            with self.assertRaises(frappe.PermissionError):
                api.link(revision.document, "Note", self.target.name)
        frappe.set_user("Administrator")
        frappe.share.remove("Note", self.target.name, AUTHOR)
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.PermissionError):
            api.get_document(revision.document)

    def test_allowed_types_limit_new_links_and_an_empty_list_restores_choices(self):
        frappe.set_user(AUTHOR)
        revision = self._ingest()
        existing = api.link(revision.document, "Note", self.target.name)
        self.settings.set(c.LINK_DOCTYPES, [{"document_type": "Project"}])

        with self.assertRaises(frappe.PermissionError):
            self._ingest(primary_doctype="Note", primary_name=self.target.name)
        with self.assertRaises(frappe.PermissionError):
            api.link(revision.document, "Note", self.target.name, revision=revision.name)
        self.assertEqual(search_types("DocType", "Note", "name", 0, 10), [])
        self.assertEqual(search_records("Note", self.target.name, "name", 0, 10), [])
        self.assertEqual(api.get_document(revision.document)["references"][0]["id"], existing["name"])

        self.settings.set(c.LINK_DOCTYPES, [])
        self.assertIn(("Note",), search_types("DocType", "Note", "name", 0, 10))
        self.assertTrue(api.link(revision.document, "Note", self.target.name, revision=revision.name))

    def test_custom_company_link_and_ambiguous_rule_control_new_associations(self):
        from dinext_dms.access import target_company
        from dinext_dms.tests.test_document_field_metadata import custom_metadata

        def field(name, doctype="Company"):
            return {"fieldname": name, "fieldtype": "Link", "options": doctype}

        with custom_metadata("Note", [field("custom_legal_entity")]):
            target = frappe.get_doc("Note", self.target.name)
            target.custom_legal_entity = COMPANY
            self.assertEqual(target_company(target), COMPANY)

        with custom_metadata("Note", [field("custom_legal_entity"), field("custom_billing_entity")]):
            target = frappe.get_doc("Note", self.target.name)
            target.custom_legal_entity = COMPANY
            self.assertFalse(link_rules.can_link_target(target, "Administrator"))
            rule = self.settings.append(c.LINK_RULES, {"target_doctype": "Note", "required_permission": "Read",
                                                      "company_field_path": "custom_legal_entity"})
            link_rules.validate_settings(self.settings)
            self.assertTrue(link_rules.can_link_target(target, "Administrator"))
            self.assertEqual(target_company(target), COMPANY)

        with custom_metadata("Note", [field("custom_project", "Project")]):
            project = frappe.get_doc({
                "doctype": "Project", "project_name": "DMS synthetic mapping " + frappe.generate_hash(length=9),
                "company": COMPANY,
            }).insert()
            target = frappe.get_doc("Note", self.target.name)
            target.custom_project = project.name
            rule.company_field_path = "custom_project.company"
            link_rules.validate_settings(self.settings)
            self.assertEqual(target_company(target), COMPANY)
            rule.company_field_path = "custom_project.project_name"
            with self.assertRaises(frappe.ValidationError):
                link_rules.validate_settings(self.settings)

    def test_company_is_inferred_through_a_custom_link_outside_project(self):
        from dinext_dms.access import target_company
        from dinext_dms.tests.test_document_field_metadata import custom_metadata

        title = "DMS Company via Department " + frappe.generate_hash(length=8)
        department = frappe.get_doc({
            "doctype": "Department", "department_name": title, "company": COMPANY,
        }).insert()
        with custom_metadata("Note", [{
            "fieldname": "custom_business_unit", "fieldtype": "Link", "options": department.doctype,
        }]):
            target = frappe.get_doc("Note", self.target.name)
            target.custom_business_unit = department.name
            self.assertEqual(target_company(target), COMPANY)
            self.assertTrue(link_rules.can_link_target(target, "Administrator", company=COMPANY))
            self.assertFalse(link_rules.can_link_target(target, "Administrator", company="Another company"))
            with (
                patch("dinext_dms.access.get_permitted_fields", return_value=["custom_business_unit"]),
                patch("dinext_dms.access.check_target", return_value=None),
            ):
                self.assertIsNone(target_company(target, disclose_to=AUTHOR))

    def test_form_docinfo_keeps_a_readable_link_after_type_is_removed(self):
        from dinext_dms.document_desk import get_docinfo

        frappe.set_user(AUTHOR)
        revision = self._ingest()
        existing = api.link(revision.document, "Note", self.target.name)
        self.settings.set(c.LINK_DOCTYPES, [{"document_type": "Project"}])

        get_docinfo(doctype="Note", name=self.target.name)
        self.assertTrue(frappe.response.docinfo.dms_attachments["has_related_documents"])
        api.unlink(revision.document, existing["name"])
        get_docinfo(doctype="Note", name=self.target.name)
        self.assertFalse((frappe.response.docinfo.get("dms_attachments") or {}).get("has_related_documents"))

    def test_company_form_filter_returns_only_documents_linked_to_the_company_record(self):
        from dinext_dms.catalog import list_documents, parse_related_records

        linked = self._ingest(primary_doctype="Company", primary_name=COMPANY)
        unlinked = self._ingest()
        records = parse_related_records({"related_records": [{"doctype": "Company", "name": COMPANY, "exact": True}]})
        results = list_documents(scope="related", related_records=records)["items"]
        self.assertIn(linked.document, {row["document"] for row in results})
        self.assertNotIn(unlinked.document, {row["document"] for row in results})

    def test_an_installed_custom_type_can_be_allowed(self):
        name = "DMS Link Target " + frappe.generate_hash(length=9)
        frappe.get_doc({
            "doctype": "DocType", "name": name, "module": "Dinext DMS", "custom": 1, "issingle": 1,
            "fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
            "permissions": [{"role": "System Manager", "read": 1, "write": 1}],
        }).insert()
        self.addCleanup(frappe.clear_cache, doctype=name)
        self.settings.set(c.LINK_DOCTYPES, [{"document_type": name}])
        link_rules.validate_settings(self.settings)
        self.assertEqual(search_types("DocType", name, "name", 0, 10), [(name,)])
        document = self._ingest(primary_doctype=name, primary_name=name)
        self.assertEqual(api.get_document(document.document)["primary_context"]["doctype"], name)

    def test_standalone_context_checks_only_new_relationships(self):
        frappe.set_user("Administrator")
        native = frappe.get_doc({
            "doctype": c.DOCUMENT, "title": "Standalone DMS type rule",
            "party_type": "Note", "party_name": self.target.name,
        }).insert()
        self.settings.set(c.LINK_DOCTYPES, [{"document_type": "Project"}])
        native.title = "Standalone DMS edit with historical relationship"
        native.save()
        with self.assertRaises(frappe.PermissionError):
            frappe.get_doc({
                "doctype": c.DOCUMENT, "title": "Excluded standalone type",
                "party_type": "Note", "party_name": self.target.name,
            }).insert()

    def test_live_rules_block_new_bindings_on_write_and_submitted(self):
        frappe.set_user(AUTHOR)
        for required_permission, submitted, should_block in (
            ("Read", 0, False), ("Write", 0, True), ("Read", 1, True),
        ):
            rule = frappe._dict(required_permission=required_permission, block_if_submitted=submitted)
            frappe.db.set_value("Note", self.target.name, "docstatus", submitted)
            with patch.object(link_rules, "rule_for", return_value=rule):
                target = link_rules.check_link_target("Note", self.target.name, user=AUTHOR)
                self.assertEqual(target is None, should_block)

    def test_target_picker_returns_installed_types_and_applies_record_policy(self):
        frappe.set_user(AUTHOR)
        self.assertIn(("Note",), search_types("DocType", "Note", "name", 0, 10))
        suggestions = search_link("DocType", "Note", query="dinext_dms.target_picker.search_types")
        self.assertIn("Note", {row["value"] for row in suggestions})
        self.assertNotIn(("DocField",), search_types("DocType", "DocField", "name", 0, 10))
        request = ("Note", self.target.name, "name", 0, 10)
        self.assertTrue(any(row[0] == self.target.name for row in search_records(*request)))
        rule = frappe._dict(required_permission="Write", block_if_submitted=0)
        with patch.object(link_rules, "rule_for", return_value=rule):
            self.assertEqual(search_records(*request), [])
            self.assertTrue(any(row[0] == self.target.name for row in search_records(*request, {"purpose": "read"})))

    def test_single_uses_canonical_name_and_type_creation(self):
        target = check_target("System Settings", "System Settings", user="Administrator")
        self.assertIsNotNone(target)
        self.assertIsNone(check_target("System Settings", "arbitrary-name", user="Administrator"))
        self.assertIsNotNone(check_target(
            "System Settings", "System Settings", user="Administrator", creation=target.meta.creation,
        ))

    def test_reader_cannot_add_reference(self):
        revision = self._ingest()
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            api.link(revision.document, "Note", self.target.name)


class TestLinkTypeSettings(FrappeTestCase):
    def test_selected_types_and_an_intentionally_empty_list_survive_setup(self):
        from dinext_dms.setup import configure_link_doctypes

        frappe.set_user("Administrator")
        frappe.db.savepoint("link_doctype_settings")
        try:
            settings = frappe.get_doc(c.SETTINGS)
            field = settings.meta.get_field(c.LINK_DOCTYPES)
            self.assertEqual((field.fieldtype, field.options), ("Table MultiSelect", "User Select Document Type"))
            for names in ({"Project", "Contract"}, set()):
                settings.set(c.LINK_DOCTYPES, [{"document_type": name} for name in sorted(names)])
                settings.save()
                configure_link_doctypes()
                self.assertEqual(link_rules.allowed_link_doctypes(), names)
        finally:
            frappe.db.rollback(save_point="link_doctype_settings")
            frappe.clear_document_cache(c.SETTINGS, c.SETTINGS)
