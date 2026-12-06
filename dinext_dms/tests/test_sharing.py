from hashlib import sha256
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.tests.utils import FrappeTestCase

from document_management.frappe_document_management.utils import document_sharing as native
from dinext_dms import constants as c, sharing
from dinext_dms.ingestion import ingest
from dinext_dms.revisions import register_archive
from dinext_dms.storage import remove_blob, write_blob
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, seed
from dinext_dms.versions import version_filters


# The content boundary checks PDF magic and SHA. No viewer is needed by these server tests.
PDF = b"%PDF-1.4\nsynthetic DMS external link"
ORIGINAL = b"Synthetic private original for DMS external link"


class TestDinextGuestShare(FrappeTestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        seed(with_workflow=False)
        frappe.db.savepoint("dms_guest_share")
        self.addCleanup(self._restore)
        frappe.get_doc("User", AUTHOR).add_roles(sharing.PUBLISHER)
        frappe.db.set_value(c.CATEGORY, ARCHIVE_CATEGORY, sharing.CATEGORY_POLICY, 1)
        self.addCleanup(frappe.clear_document_cache, c.CATEGORY, ARCHIVE_CATEGORY)
        enabled = patch.dict(frappe.conf, {sharing.ENABLED_CONFIG: 1})
        enabled.start()
        self.addCleanup(enabled.stop)
        self.revision = self._archive()
        self.preview_hash = write_blob(self.revision.source_version_id, "preview", PDF)
        self.addCleanup(remove_blob, self.revision.source_version_id, "preview", self.preview_hash)
        frappe.db.set_value(
            c.VERSION, version_filters(self.revision.document, name=self.revision.source_version_id),
            "preview_checksum", self.preview_hash,
        )

    def _restore(self):
        frappe.set_user("Administrator")
        frappe.db.rollback(save_point="dms_guest_share")
        frappe.clear_cache(user=AUTHOR)

    def _archive(self, *, document=None, filename="private-original.txt", content=ORIGINAL):
        frappe.set_user(AUTHOR)
        record = ingest(
            document=document,
            title="DMS external share acceptance",
            operation_id=frappe.generate_hash(length=24),
            filename=filename,
            content=content,
            company=None if document else COMPANY,
            category=None if document else ARCHIVE_CATEGORY,
            management_mode=None if document else c.ARCHIVE,
        )
        if not document:
            self.addCleanup(remove_blob, record.source_version_id, "original", record.original_sha256)
        return register_archive(record.name, frappe.generate_hash(length=24))

    def _issue(self, **kwargs):
        result = sharing.create_share_link(self.revision.document, **kwargs)
        return result.name, parse_qs(urlsplit(result.url).query)["token"][0]

    def _assert_guest_denied(self, token):
        frappe.set_user("Guest")
        for read in (native.get_shared_document_context, native.download_shared_document):
            with self.assertRaises(frappe.PermissionError):
                read(token)

    def test_default_link_only_serves_the_pinned_pdf(self):
        name, token = self._issue()
        link = frappe.get_doc(sharing.DOCTYPE, name)
        self.assertEqual(link.get(sharing.REVISION_FIELD), self.revision.name)
        self.assertEqual(link.get(sharing.SHA_FIELD), self.revision.original_sha256)
        self.assertEqual(link.get(sharing.PREVIEW_SHA_FIELD), self.preview_hash)
        self.assertEqual(link.token_hash, native._token_hash(token))

        frappe.set_user("Guest")
        context = native.get_shared_document_context(token)
        self.assertEqual(context["kind"], "pdf")
        self.assertFalse(context["show_download_button"])
        response = native.download_shared_document(token, download=0)
        self.assertEqual(response.get_data(), PDF)
        self.assertEqual(response.mimetype, "application/pdf")
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        with self.assertRaises(frappe.PermissionError):
            native.download_shared_document(token, download=1)

    def test_live_link_survives_a_card_rule_but_new_links_require_access(self):
        from document_management.frappe_document_management.utils.document_provider import provider_write

        _, token = self._issue()
        parent = frappe.get_doc(c.DOCUMENT, self.revision.document)
        parent.append("roles_with_access", {"role": c.APPROVER})
        with provider_write(c.PROVIDER):
            parent.save(ignore_permissions=True)

        with self.assertRaises(frappe.PermissionError):
            self._issue()
        frappe.set_user("Guest")
        self.assertEqual(native.download_shared_document(token, download=0).get_data(), PDF)

    def test_native_passcode_and_view_fields_apply_to_the_pinned_revision(self):
        name, token = self._issue(passcode="test-protection", max_views=1)
        rows = sharing.get_share_links(self.revision.document)
        row = next(entry for entry in rows if entry.name == name)
        self.assertTrue(row.has_passcode)
        self.assertNotIn("passcode_hash", row)
        self.assertEqual((row.max_views, row.access_count), (1, 0))
        frappe.set_user("Guest")
        self.assertTrue(native.get_shared_document_context(token)["requires_passcode"])
        with self.assertRaises(frappe.PermissionError):
            native.download_shared_document(token, download=0, passcode="wrong-password")
        self.assertEqual(frappe.db.get_value(sharing.DOCTYPE, name, "access_count"), 0)
        self.assertEqual(native.download_shared_document(token, download=0, passcode="test-protection").get_data(), PDF)
        self.assertEqual(frappe.db.get_value(sharing.DOCTYPE, name, "access_count"), 1)
        with patch.object(native, "_is_recent_view", return_value=False), self.assertRaises(frappe.PermissionError):
            native.download_shared_document(token, download=0, passcode="test-protection")

    def test_original_requires_an_explicit_mode_and_is_an_attachment(self):
        name, token = self._issue(file_version="Original")
        frappe.set_user("Guest")
        context = native.get_shared_document_context(token)
        self.assertEqual(context["kind"], "pdf")
        self.assertTrue(context["show_download_button"])
        self.assertEqual(native.download_shared_document(token, download=0).get_data(), PDF)
        response = native.download_shared_document(token, download=1)
        self.assertEqual(response.get_data(), ORIGINAL)
        self.assertTrue(response.headers["Content-Disposition"].startswith("attachment"))
        self.assertEqual(response.mimetype, "application/octet-stream")
        self.assertFalse(frappe.db.exists("File", self.revision.original_file))

    def test_preview_only_link_never_serves_original_pdf_bytes(self):
        self.revision = self._archive(filename="private-original.pdf", content=PDF)
        with self.assertRaisesRegex(frappe.ValidationError, "PDF preview is not ready"):
            self._issue()
        frappe.db.set_value(
            c.VERSION, version_filters(self.revision.document, name=self.revision.source_version_id),
            "preview_checksum", self.revision.original_sha256,
        )
        with self.assertRaisesRegex(frappe.ValidationError, "PDF preview is not ready"):
            self._issue(file_version=sharing.ORIGINAL, hide_download_button=1)

        name, token = self._issue(file_version=sharing.ORIGINAL)
        frappe.set_user("Guest")
        self.assertEqual(native.download_shared_document(token, download=0).get_data(), PDF)
        self.assertEqual(native.download_shared_document(token, download=1).get_data(), PDF)
        frappe.db.set_value(sharing.DOCTYPE, name, "file_version", sharing.PREVIEW)
        self._assert_guest_denied(token)

    def test_guest_pdf_uses_distinct_rendered_bytes_when_original_pdf_had_no_preview(self):
        self.revision = self._archive(filename="private-original.pdf", content=PDF)
        version = self.revision.source_version_id
        filters = version_filters(self.revision.document, name=version)
        frappe.db.set_value(c.VERSION, filters, "preview_status", "Completed")
        rendered = PDF + b" from PDF renderer"
        checksum = sha256(rendered).hexdigest()
        self.addCleanup(remove_blob, version, "preview", checksum)

        with patch.object(sharing, "_render_guest_pdf", return_value=rendered) as render:
            name, token = self._issue()
        render.assert_called_once_with(PDF)
        link = frappe.get_doc(sharing.DOCTYPE, name)
        self.assertEqual(link.get(sharing.PREVIEW_SHA_FIELD), checksum)
        self.assertNotEqual(checksum, link.get(sharing.SHA_FIELD))
        self.assertEqual(frappe.db.get_value(c.VERSION, filters, "preview_checksum"), checksum)

        frappe.set_user("Guest")
        response = native.download_shared_document(token, download=0)
        self.assertEqual(response.get_data(), rendered)
        with self.assertRaises(frappe.PermissionError):
            native.download_shared_document(token, download=1)

    def test_site_category_and_role_must_authorize_issuance_and_guest_access(self):
        name, token = self._issue()
        with patch.dict(frappe.conf, {sharing.ENABLED_CONFIG: 0}):
            with self.assertRaises(frappe.PermissionError):
                self._issue()
            self._assert_guest_denied(token)

        frappe.db.set_value(c.CATEGORY, ARCHIVE_CATEGORY, sharing.CATEGORY_POLICY, 0)
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.PermissionError):
            self._issue()
        self._assert_guest_denied(token)

        frappe.db.set_value(c.CATEGORY, ARCHIVE_CATEGORY, sharing.CATEGORY_POLICY, 1)
        frappe.set_user("Administrator")
        frappe.get_doc("User", AUTHOR).remove_roles(sharing.PUBLISHER)
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.PermissionError):
            self._issue()
        self._assert_guest_denied(token)

    def test_a_new_effective_revision_with_identical_file_bytes_invalidates_the_link(self):
        name, token = self._issue()
        successor = self._archive(document=self.revision.document)
        self.assertEqual(successor.original_sha256, self.revision.original_sha256)
        with self.assertRaises(frappe.PermissionError):
            self._issue(revision=self.revision.name)
        self._assert_guest_denied(token)

    def test_changed_preview_digest_never_switches_a_live_link_to_another_preview(self):
        name, token = self._issue()
        version = self.revision.source_version_id
        replacement = write_blob(version, "preview", PDF + b" new")
        self.addCleanup(remove_blob, version, "preview", replacement)
        frappe.db.set_value(c.VERSION, version_filters(self.revision.document, name=version), "preview_checksum", replacement)
        self._assert_guest_denied(token)

    def test_expiry_and_revocation_deny_both_response_paths(self):
        expired, expired_token = self._issue()
        name, token = self._issue()
        frappe.db.set_value(sharing.DOCTYPE, expired, "expires_at", "2000-01-01 00:00:00")
        self._assert_guest_denied(expired_token)
        frappe.set_user(AUTHOR)
        sharing.revoke_share_link(name)
        self._assert_guest_denied(token)
        comments = frappe.get_all(
            "Comment", filters={"reference_doctype": c.DOCUMENT, "reference_name": self.revision.document},
            pluck="content",
        )
        audit = [comment for comment in comments if name in comment]
        self.assertEqual(len(audit), 2)
        self.assertTrue(all(token not in comment for comment in audit))
