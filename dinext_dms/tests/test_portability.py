import hashlib
import json
import tempfile
import unittest
import warnings
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import frappe
from frappe.tests.utils import FrappeTestCase
from werkzeug.wrappers import Request

from dinext_dms import constants as c
from dinext_dms import portability as p
from dinext_dms.ingestion import ingest
from dinext_dms.lifecycle import set_document_dates
from dinext_dms.storage import _blob_path
from dinext_dms.tests.fixtures import ARCHIVE_CATEGORY, AUTHOR, COMPANY, READER, seed
from dinext_dms.tests.test_native_features import make_revision, register
from document_management.frappe_document_management.utils import archive_portability as archive


def package(extra=None, mutate=None):
    stream = BytesIO()
    with ZipFile(stream, "w") as zf:
        files = []
        for number in ("1", "2"):
            content = number.encode()
            original = archive.write_archive_member(zf, "DOC-A", number, "original", "notice.txt", content)
            files.append({"version_number": number, "original": original})
        manifest = {
            "format": archive.ARCHIVE_FORMAT, "version": 2, "dependencies": {},
            "documents": [{"source_name": "DOC-A", "metadata": {"title": "Notice"},
                           "versions": files, "shares": [{"user": "private@example.com"}]}],
        }
        if mutate:
            mutate(manifest)
        zf.writestr("manifest.json", json.dumps(manifest))
        if extra:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                zf.writestr(*extra)
    stream.seek(0)
    return ZipFile(stream)


def invalid(message, exc=frappe.ValidationError, **kwargs):
    raise exc(message)


@patch.object(frappe, "throw", invalid)
class TestArchiveInspection(unittest.TestCase):
    def test_review_lists_every_version_and_discards_permissions(self):
        with package() as zf:
            rows = p._inspect(zf)
        self.assertEqual([v["version"] for v in rows[0]["versions"]], ["1", "2"])
        self.assertNotIn("shares", rows[0])
        self.assertEqual(rows[0]["versions"][0]["sha256"], hashlib.sha256(b"1").hexdigest())

    def test_review_reads_native_dates_and_accepts_older_archives(self):
        def dated(manifest):
            manifest["documents"][0]["metadata"].update(expiry_date="2028-02-29", review_date="2027-05-30")

        for update, wanted in ((dated, ("2028-02-29", "2027-05-30")), (None, (None, None))):
            with self.subTest(wanted=wanted), package(mutate=update) as zf:
                reviewed, = p._inspect(zf)
                self.assertEqual((reviewed.get("expiry_date"), reviewed.get("review_date")), wanted)

    def test_invalid_native_date_is_rejected_during_preview(self):
        def bad_date(manifest):
            manifest["documents"][0]["metadata"]["expiry_date"] = "2027-02-29"

        with package(mutate=bad_date) as zf, self.assertRaises(frappe.ValidationError):
            p._inspect(zf)

    def test_export_takes_dates_from_the_authorized_parent_and_title_from_the_sealed_revision(self):
        from datetime import date

        parent = frappe._dict(name="DOC-A", title="Working title", expiry_date=date(2028, 2, 29),
                              review_date=date(2027, 5, 30))
        rev = frappe._dict(name="REV-1", document=parent.name, title="Sealed title", creation="2026-01-01",
                           sealed_at="2026-01-02", revision_number=1,
                           original_sha256=hashlib.sha256(b"data").hexdigest())
        stream = BytesIO()
        with (
            patch.object(frappe, "get_doc", side_effect=lambda dt, name: parent if dt == c.DOCUMENT else rev),
            patch.object(p, "require_document"), patch.object(p, "require_revision"),
            patch("dinext_dms.document_fields.managed_payload", return_value={"values": {
                "expiry_date": parent.expiry_date.isoformat(), "review_date": parent.review_date.isoformat(),
            }}),
            patch.object(p, "read_original", return_value=("notice.txt", b"data")),
            patch.object(p, "get_max_extract_size", return_value=len(b"data")),
            ZipFile(stream, "w") as zf,
        ):
            p._export_versions(zf, [{"document": parent.name, "revision": rev.name}], previews=False)
        with ZipFile(stream) as zf:
            entry, = archive.read_archive_manifest(zf)["documents"]
        self.assertEqual(entry["metadata"], {"title": "Sealed title", "expiry_date": "2028-02-29",
                                             "review_date": "2027-05-30"})

    def test_download_rechecks_exported_field_access_and_rejects_legacy_pins(self):
        from dinext_dms import document_fields

        parent = frappe._dict(name="DOC-A")
        rev = frappe._dict(
            name="REV-1", document=parent.name, title="Sealed title", creation="2026-01-01",
            sealed_at="2026-01-02", revision_number=1, original_sha256=hashlib.sha256(b"data").hexdigest(),
            current_field_values='{"ocr_content":"private text"}',
        )
        visible = {"ocr_content": "private text"}
        export_package = p.export_package.__wrapped__
        download_package = p.download_package.__wrapped__
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(p, "_package_root", return_value=Path(directory)),
            patch.object(p, "_actor", return_value="reader"),
            patch.object(p, "_export_source", return_value=(parent, rev)),
            patch.object(p, "read_original", return_value=("notice.txt", b"data")),
            patch.object(document_fields, "managed_payload", return_value={"values": visible}),
        ):
            selection = [{"document": parent.name, "revision": rev.name}]
            key = export_package(selection)["package_id"]
            response = download_package(key)
            with ZipFile(BytesIO(response.data)) as zf:
                manifest = archive.read_archive_manifest(zf)
            version, = manifest["documents"][0]["versions"]
            self.assertEqual(version["document_fields"], visible)

            visible.clear()
            with self.assertRaises(frappe.PermissionError):
                download_package(key)

            with p._new_package("export") as (legacy_key, path, meta):
                path.write_bytes(response.data)
                # The former format already recorded a digest, but did not include the shared dates.
                meta["revisions"] = [[parent.name, rev.name, rev.original_sha256, p.fingerprint({})]]
            with self.assertRaises(frappe.PermissionError):
                download_package(legacy_key)

    def test_each_shared_date_uses_card_permissions_before_export_and_download(self):
        from dinext_dms import document_fields

        dates = {"expiry_date": "2028-02-29", "review_date": "2027-05-30"}
        parent = frappe._dict(name="DOC-A", **dates)
        revision = frappe._dict(name="v1", document=parent.name, title="Published", revision_number=1,
                                original_sha256=hashlib.sha256(b"data").hexdigest(), sealed_at="2026-01-01")
        selection = [{"document": parent.name, "revision": revision.name}]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(p, "_package_root", return_value=Path(directory)),
            patch.object(p, "_actor", return_value="reader"),
            patch.object(p, "_export_source", return_value=(parent, revision)),
            patch.object(p, "read_original", return_value=("source.txt", b"data")),
            patch.object(document_fields, "managed_payload") as payload,
        ):
            for date in dates:
                with self.subTest(date=date):
                    payload.return_value = {"values": {date: dates[date]}}
                    key = p.export_package.__wrapped__(selection)["package_id"]
                    with ZipFile(BytesIO(p.download_package.__wrapped__(key).data)) as zf:
                        document, = archive.read_archive_manifest(zf)["documents"]
                        self.assertEqual(document["metadata"], {"title": "Published", date: dates[date]})
                    payload.return_value = {"values": {}}
                    with self.assertRaises(frappe.PermissionError):
                        p.download_package.__wrapped__(key)

    def test_duplicate_and_unlisted_entries_fail(self):
        for extra in [("manifest.json", b"{}"), ("extra.txt", b"extra")]:
            with self.subTest(extra=extra[0]), package(extra=extra) as zf:
                with self.assertRaises(frappe.ValidationError):
                    p._inspect(zf)

    def test_shared_manifest_reader_rejects_backslash_paths(self):
        with package(extra=("folder\\extra.txt", b"extra")) as zf:
            with self.assertRaises(frappe.ValidationError):
                archive.read_archive_manifest(zf)

    def test_shared_blob_writer_preserves_file_on_name_collision(self):
        with tempfile.TemporaryDirectory() as directory, package() as zf:
            existing = Path(directory) / "archive-existing.txt"
            existing.write_bytes(b"existing")
            descriptor = archive.read_archive_manifest(zf)["documents"][0]["versions"][0]["original"]
            with patch.object(frappe, "generate_hash", return_value="existing"), patch.object(
                frappe, "get_site_path", return_value=str(existing)
            ):
                with self.assertRaises(FileExistsError):
                    archive._extract_blob(zf, descriptor, "unused", "attachment")
            self.assertEqual(existing.read_bytes(), b"existing")

    def test_checksum_and_cross_version_assignment_fail(self):
        def wrong_digest(manifest):
            manifest["documents"][0]["versions"][1]["original"]["checksum"] = "f" * 64

        def repeated_path(manifest):
            versions = manifest["documents"][0]["versions"]
            versions[1]["original"] = versions[0]["original"]

        for mutate in (wrong_digest, repeated_path):
            with self.subTest(mutate=mutate.__name__), package(mutate=mutate) as zf:
                with self.assertRaises(frappe.ValidationError):
                    p._inspect(zf)

    def test_missing_and_duplicate_selection_fail(self):
        with package() as zf:
            rows = p._inspect(zf)
        with self.assertRaises(frappe.ValidationError):
            p._map_versions(rows, [{"document": "DOC-A", "version": "absent"}])
        with self.assertRaises(frappe.ValidationError):
            p._map_versions(rows, [{"document": "DOC-A", "version": "1"}] * 2)

    def test_invalid_compressed_payload_raises_validation_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "damaged.zip"
            with ZipFile(path, "w", ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", "{}")
                member = zf.getinfo("manifest.json")
            with path.open("r+b") as stream:
                stream.seek(member.header_offset + len(member.FileHeader()))
                stream.write(b"\xff" * member.compress_size)
            with self.assertRaises(frappe.ValidationError), p._open_archive(path) as zf:
                archive.read_archive_manifest(zf)

    def test_expiry_and_owner_are_checked_before_use(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            p, "_package_root", return_value=Path(directory)
        ), patch.object(p, "_actor", return_value="reader"), patch.object(frappe, "get_cached_value", return_value=24):
            with p._new_package("export") as (key, path, metadata):
                path.write_bytes(b"ZIP")
            with patch.object(p, "_actor", return_value="other"):
                with self.assertRaises(frappe.PermissionError):
                    p._get_package(key, "export")
            with patch.object(p.time, "time", return_value=p._package_expiry(path, metadata) + 1):
                with self.assertRaises(frappe.PermissionError):
                    p._get_package(key, "export")
                p.cleanup_expired_packages()
            self.assertFalse(path.exists())


class TestArchiveTransfer(FrappeTestCase):
    def setUp(self):
        super().setUp()
        frappe.set_user("Administrator")
        self.addCleanup(frappe.set_user, "Administrator")
        seed(with_workflow=False)
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(p, "_package_root", return_value=Path(folder)))
        self.enterContext(patch("frappe.enqueue"))
        self.enterContext(patch.object(p, "_import_session", return_value="synthetic-archive-session"))

    def test_folder_is_checked_again_on_zip_download_and_import_confirmation(self):
        from dinext_dms.folders import manage_folder

        folder = manage_folder("create", title="DMS-LOCAL-DEMO ZIP " + frappe.generate_hash(length=8))["name"]
        source = make_revision(field_values={"folder": folder})
        register(source)
        selection = [{"document": source.document, "revision": source.name}]
        frappe.set_user(AUTHOR)
        package_id = p.export_package(selection)["package_id"]
        content = p.download_package(package_id).data
        with ZipFile(BytesIO(content)) as zf:
            version, = p._inspect(zf)[0]["versions"]
            self.assertEqual(version["field_values"]["folder"], folder)
        request = Request.from_values(method="POST", data={"file": (BytesIO(content), "folder.zip")})
        with patch.object(frappe, "request", request):
            reviewed = p.preview_import()["package_id"]
        mappings = [{"document": source.document, "version": "1", "company": COMPANY, "category": ARCHIVE_CATEGORY}]
        result = p.confirm_import(reviewed, mappings, frappe.generate_hash())
        self.assertEqual(frappe.db.get_value(c.REVISION, result["documents"][0]["revision"], "folder"), folder)

        frappe.set_user("Administrator")
        manage_folder("update", folder, is_private=1)
        frappe.set_user(AUTHOR)
        with self.assertRaises(frappe.PermissionError):
            p.download_package(package_id)
        with self.assertRaises(frappe.PermissionError):
            p.confirm_import(reviewed, mappings, frappe.generate_hash())
        fresh = p.export_package(selection)["package_id"]
        with ZipFile(BytesIO(p.download_package(fresh).data)) as zf:
            manifest = archive.read_archive_manifest(zf)
            self.assertNotIn(folder, json.dumps(manifest))

    def test_category_and_permlevel_dates_match_desk_and_invalidate_prepared_zip(self):
        from frappe.custom.doctype.property_setter.property_setter import make_property_setter
        from dinext_dms.document_fields import FIELD_RULES, managed_payload

        first = make_revision()
        register(first)
        set_document_dates(first.document, "2028-02-29", "2027-05-30")
        selection = [{"document": first.document, "revision": first.name}]
        self.addCleanup(frappe.clear_cache, doctype=c.DOCUMENT)
        self.addCleanup(frappe.clear_document_cache, c.CATEGORY, ARCHIVE_CATEGORY)
        frappe.db.savepoint("dms_zip_field_permissions")
        self.addCleanup(frappe.db.rollback, save_point="dms_zip_field_permissions")
        frappe.set_user(READER)
        package_id = p.export_package(selection)["package_id"]
        frappe.set_user("Administrator")
        category = frappe.get_doc(c.CATEGORY, ARCHIVE_CATEGORY)
        category.append(FIELD_RULES, {"fieldname": "review_date", "visibility": "Hide"})
        category.save()
        make_property_setter(c.DOCUMENT, "expiry_date", "permlevel", 8, "Int")
        frappe.clear_cache(doctype=c.DOCUMENT)
        frappe.set_user(READER)
        with self.assertRaises(frappe.PermissionError):
            p.download_package(package_id)
        parent = frappe.get_doc(c.DOCUMENT, first.document)
        values = managed_payload(parent, frappe.get_doc(c.REVISION, first.name))["values"]
        self.assertNotIn("review_date", values)
        self.assertNotIn("expiry_date", values)
        package_id = p.export_package(selection)["package_id"]
        with ZipFile(BytesIO(p.download_package(package_id).data)) as zf:
            doc, = archive.read_archive_manifest(zf)["documents"]
            self.assertNotIn("review_date", doc["metadata"])
            self.assertNotIn("expiry_date", doc["metadata"])

    def test_export_denies_mixed_revision_permissions_and_download_after_revocation(self):
        first = make_revision(content=b"Portable first revision")
        register(first)
        from frappe.utils import add_days, getdate
        second = make_revision(document=first.document, content=b"Portable second revision",
                               field_values={c.EFFECTIVE_DATE: str(add_days(getdate(), 1))})
        register(second)
        user = frappe.get_doc("User", READER)
        editor = user.append("roles", {"role": c.EDITOR})
        editor.db_insert()
        self.addCleanup(frappe.clear_cache, user=READER)
        frappe.clear_cache(user=READER)
        frappe.set_user(READER)
        rows = [{"document": first.document, "revision": record.name} for record in (first, second)]
        public = p.export_package([{"document": first.document}])
        with ZipFile(BytesIO(p.download_package(public["package_id"]).data)) as zf:
            self.assertEqual([v["version"] for v in p._inspect(zf)[0]["versions"]], ["1"])
        mixed = p.export_package(rows)

        frappe.db.delete("Has Role", {"name": editor.name})
        frappe.clear_cache(user=READER)
        with self.assertRaises(frappe.PermissionError):
            p.export_package(rows)
        with self.assertRaises(frappe.PermissionError):
            p.download_package(mixed["package_id"])
        first_only = p.export_package(rows[:1])
        with ZipFile(BytesIO(p.download_package(first_only["package_id"]).data)) as zf:
            self.assertEqual([v["version"] for v in p._inspect(zf)[0]["versions"]], ["1"])

    def test_dinext_archive_restores_in_standalone_with_latest_selected_version(self):
        from document_management.frappe_document_management.utils.archive_lifecycle import permanently_delete_document
        from document_management.frappe_document_management.utils.file_crypto import read_file_bytes

        first = make_revision(content=b"V2 interoperability first")
        register(first)
        second = make_revision(document=first.document, content=b"V2 interoperability second")
        register(second)
        exported = p.export_package([{"document": record.document, "revision": record.name}
                                     for record in (second, first)])
        data = p.download_package(exported["package_id"]).data
        with patch("document_management.frappe_document_management.doctype.document.document.Document.enqueue_processing"):
            restored = archive.restore_document_archive(data)["documents"][0]
        self.addCleanup(permanently_delete_document, restored)
        document = frappe.get_doc(c.DOCUMENT, restored)
        self.assertEqual(str(document.current_version), "2")
        self.assertEqual([read_file_bytes(row.attachment) for row in document.versions],
                         [b"V2 interoperability first", b"V2 interoperability second"])

    def test_dates_restore_once_for_new_documents_and_stay_local_for_existing_targets(self):
        from dinext_dms.revisions import snapshot_fields
        source = make_revision(content=b"Synthetic dated archive", field_values={c.EFFECTIVE_DATE: "2024-02-29"})
        register(source)
        set_document_dates(source.document, "2028-02-29", "2027-05-30")
        exported = p.export_package([{"document": source.document}])
        content = p.download_package(exported["package_id"]).data
        with ZipFile(BytesIO(content)) as zf:
            self.assertEqual(p._inspect(zf)[0]["versions"][0]["field_values"][c.EFFECTIVE_DATE], "2024-02-29")
        request = Request.from_values(method="POST", data={"file": (BytesIO(content), "dated.zip")})
        with patch.object(frappe, "request", request):
            reviewed = p.preview_import()

        def dates(name):
            parent = frappe.get_doc(c.DOCUMENT, name)
            return tuple(str(parent.get(field)) if parent.get(field) else None
                         for field in ("expiry_date", "review_date"))

        identifier = reviewed["package_id"]
        selection = {"document": source.document, "version": "1"}
        mapping = [{**selection, "company": COMPANY, "category": ARCHIVE_CATEGORY}]
        operation = frappe.generate_hash(length=22)
        created = p.confirm_import(identifier, mapping, operation)
        new_parent = created["documents"][0]["document"]
        self.assertFalse(snapshot_fields(frappe.get_doc(c.REVISION, created["documents"][0]["revision"])).get(c.EFFECTIVE_DATE))
        self.assertEqual(dates(new_parent), ("2028-02-29", "2027-05-30"))
        set_document_dates(new_parent, "2030-01-02", "")
        self.assertEqual(p.confirm_import(identifier, mapping, operation), created)
        self.assertEqual(dates(new_parent), ("2030-01-02", None))

        target = make_revision(content=b"Synthetic local target")
        register(target)
        set_document_dates(target.document, "", "2031-02-03")
        mapping = [{**selection, "target": target.document}]
        operation = frappe.generate_hash(length=22)
        appended = p.confirm_import(identifier, mapping, operation)
        self.assertEqual(appended["documents"][0]["document"], target.document)
        self.assertFalse(snapshot_fields(frappe.get_doc(c.REVISION, appended["documents"][0]["revision"])).get(c.EFFECTIVE_DATE))
        self.assertEqual(dates(target.document), (None, "2031-02-03"))
        set_document_dates(target.document, "", "2032-03-04")
        self.assertEqual(p.confirm_import(identifier, mapping, operation), appended)
        self.assertEqual(dates(target.document), (None, "2032-03-04"))

    def test_import_rechecks_destinations_rolls_back_files_and_replays_success(self):
        body = BytesIO()
        sources = ["SYNTHETIC-A", "SYNTHETIC-B"]
        with ZipFile(body, "w") as zf:
            entries = []
            for source in sources:
                original = archive.write_archive_member(zf, source, "1", "original", "notice.txt", source.encode())
                entries.append({"source_name": source, "metadata": {"title": source}, "shares": [{"user": "Guest"}],
                                "versions": [{"version_number": 1, "original": original}]})
            zf.writestr("manifest.json", json.dumps({
                "format": archive.ARCHIVE_FORMAT, "version": archive.ARCHIVE_VERSION, "documents": entries,
            }))
        frappe.set_user(AUTHOR)
        body.seek(0)
        upload = Request.from_values(method="POST", data={"file": (body, "archive.zip")})
        with patch.object(frappe, "request", upload):
            reviewed = p.preview_import()
        self.assertEqual([entry["document"] for entry in reviewed["documents"]], sources)
        mappings = [{"document": source, "version": "1", "company": COMPANY, "category": ARCHIVE_CATEGORY}
                    for source in sources]
        operation = frappe.generate_hash(length=22)
        package_id = reviewed["package_id"]
        operation_id = p.fingerprint([p.validated_operation("import-archive", operation), 0])
        ingest_key = p.validated_operation("ingest", operation_id)
        self.assertFalse(frappe.db.exists(c.REVISION, {"ingest_key": ingest_key}))
        from dinext_dms.tests.fixtures import seed_attachment_project

        frappe.set_user("Administrator")
        project = seed_attachment_project("Synthetic ZIP link " + frappe.generate_hash(length=8))
        frappe.set_user(AUTHOR)
        linked = [{**mappings[0], "primary_doctype": "Project", "primary_name": project}, mappings[1]]
        with patch("dinext_dms.link_rules.allowed_link_doctypes", return_value={"Task"}):
            with self.assertRaises(frappe.PermissionError):
                p.confirm_import(package_id, linked, operation)
        self.assertFalse(frappe.db.exists(c.REVISION, {"ingest_key": ingest_key}))

        invalid = [mappings[0], {**mappings[1], "company": "Unknown Company"}]
        with self.assertRaises(frappe.PermissionError):
            p.confirm_import(package_id, invalid, operation)
        self.assertFalse(frappe.db.exists(c.REVISION, {"ingest_key": ingest_key}))

        first_write = []

        def interrupt_second_upload(**kwargs):
            if first_write:
                raise RuntimeError("Interrupted synthetic import")
            revision = ingest(**kwargs)
            first_write.append(revision)
            return revision

        with patch.object(p, "ingest", side_effect=interrupt_second_upload):
            with self.assertRaisesRegex(RuntimeError, "Interrupted synthetic import"):
                p.confirm_import(package_id, mappings, operation)
        row = first_write[0]
        blob = _blob_path(row.source_version_id, "original", row.original_sha256)
        self.assertTrue(blob.is_file())
        frappe.db.rollback()
        self.assertFalse(blob.exists())
        self.assertFalse(frappe.db.exists(c.REVISION, row.name))
        self.assertFalse(frappe.db.exists(c.DOCUMENT, row.document))

        frappe.set_user("Administrator")
        seed(with_workflow=False)
        frappe.set_user(AUTHOR)
        result = p.confirm_import(package_id, mappings, operation)
        self.assertEqual(result, p.confirm_import(package_id, list(reversed(mappings)), operation))
        with self.assertRaises(frappe.ValidationError):
            p.confirm_import(package_id, [mappings[0], {**mappings[1], "title": "Changed"}], operation)
        for record in result["documents"]:
            revision = frappe.get_doc(c.REVISION, record["revision"])
            self.assertEqual(frappe.db.get_value(c.DOCUMENT, revision.document, c.WORKING), revision.name)
            self.assertFalse(frappe.db.get_value(c.DOCUMENT, revision.document, c.EFFECTIVE))
            self.assertEqual(revision.workflow_state, c.DRAFT)
            self.assertEqual(p.read_original(revision)[1], record["source"].encode())
            self.assertFalse(frappe.db.exists("DocShare", {"share_doctype": c.DOCUMENT, "share_name": revision.document}))
